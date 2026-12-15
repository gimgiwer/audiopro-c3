//! Stereo S32_LE to 50 Hz DBAT level vectors. No PCM leaves this module.

const ANALYSIS_HZ: u32 = 50;
const INPUT_SHIFT: u32 = 12;
const DC_FRACTION: u32 = 5;
const COEFF_SHIFT: u32 = 11;
const MEAN_GATE: u32 = 128;
const REFERENCE_FLOOR: u32 = 2_048;
const QUIET_WINDOWS: u8 = 3;
const KICK_GAP_WINDOWS: u8 = 5;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) struct Bands {
    pub(crate) bass: u8,
    pub(crate) mids: u8,
    pub(crate) highs: u8,
    pub(crate) kick: u8,
}

impl Bands {
    pub(crate) const fn packet(self, seq: u8) -> [u8; 12] {
        // LED only. The motor flags and unknown BPM are both zero.
        [
            b'D', b'B', b'A', b'T', 1, 0x02, self.bass, self.mids, self.highs, self.kick, 0, seq,
        ]
    }
}

#[derive(Clone, Copy)]
struct Coefficients {
    dc: i32,
    bass: i32,
    split_high: i32,
}

impl Coefficients {
    fn for_rate(rate: u32) -> Option<Self> {
        // round(2048 * (1 - exp(-2*pi*f/fs))) at nominal 30, 255, 2250 Hz.
        // The second bass pole gives a steeper roll-off above the bass range.
        let (dc, bass, split_high) = match rate {
            44_100 => (9, 73, 562),
            48_000 => (8, 67, 522),
            _ => return None,
        };
        Some(Self {
            dc,
            bass,
            split_high,
        })
    }
}

#[derive(Default)]
struct Channel {
    dc: i32,
    bass_split: i32,
    bass: i32,
    high_split: i32,
}

#[inline]
fn pole(state: i32, input: i32, coefficient: i32) -> i32 {
    // All products fit signed 32 bits. DC is at most 2^25 difference times
    // 9; the AC paths are below 2^21 difference times 562. Rounding toward
    // nearest avoids a negative floor bias across stereo mono/antiphase.
    state + (((input - state) * coefficient + (1 << (COEFF_SHIFT - 1))) >> COEFF_SHIFT)
}

impl Channel {
    #[inline]
    fn push(&mut self, pcm: i32, coeff: Coefficients) -> [u32; 3] {
        let x = pcm >> INPUT_SHIFT;
        self.dc = pole(self.dc, x << DC_FRACTION, coeff.dc);
        let ac = x - (self.dc >> DC_FRACTION);
        self.bass_split = pole(self.bass_split, ac, coeff.bass);
        self.bass = pole(self.bass, self.bass_split, coeff.bass);
        self.high_split = pole(self.high_split, ac, coeff.split_high);
        [
            self.bass.unsigned_abs(),
            self.high_split.abs_diff(self.bass_split),
            ac.abs_diff(self.high_split),
        ]
    }
}

pub(crate) struct Detector {
    channels: [Channel; 2],
    coeff: Coefficients,
    frames: u16,
    frames_per_window: u16,
    sum: [u32; 3],
    live_input: bool,
    envelope: [u32; 3],
    reference: u32,
    bass_mean: u32,
    last_bass: u32,
    kick_gap: u8,
    quiet: u8,
    active: bool,
    latest: Option<Bands>,
}

impl Detector {
    pub(crate) fn new(rate: u32) -> Option<Self> {
        Some(Self {
            channels: [Channel::default(), Channel::default()],
            coeff: Coefficients::for_rate(rate)?,
            frames: 0,
            frames_per_window: (rate / ANALYSIS_HZ) as u16,
            sum: [0; 3],
            live_input: false,
            envelope: [0; 3],
            reference: REFERENCE_FLOOR,
            bass_mean: 0,
            last_bass: 0,
            kick_gap: 0,
            quiet: 0,
            active: false,
            latest: None,
        })
    }

    #[inline]
    pub(crate) fn feed(&mut self, left: i32, right: i32) {
        if !self.live_input {
            self.live_input =
                ((left.unsigned_abs() | right.unsigned_abs()) >> INPUT_SHIFT) >= MEAN_GATE;
        }
        let [l, r] = &mut self.channels;
        let l = l.push(left, self.coeff);
        let r = r.push(right, self.coeff);

        // Rectify before combining channels. Include every sample: selecting
        // one of eight magnitudes undersamples periodic HF in particular.
        // Worst case < 2 channels * 960 samples * 2^21, safely within u32.
        for band in 0..3 {
            self.sum[band] += l[band] + r[band];
        }
        self.frames += 1;
        if self.frames == self.frames_per_window {
            self.finish_window();
        }
    }

    pub(crate) fn take_latest(&mut self) -> Option<Bands> {
        self.latest.take()
    }

    #[cold]
    fn finish_window(&mut self) {
        let divisor = u32::from(self.frames_per_window) * 2;
        let live_input = core::mem::take(&mut self.live_input);
        let level = if live_input {
            self.sum.map(|sum| sum / divisor)
        } else {
            // Previous poles may still ring on literal silence. Do not feed
            // that ring back into the reference or create a synthetic kick.
            [0; 3]
        };
        self.sum = [0; 3];
        self.frames = 0;

        let peak = level[0].max(level[1]).max(level[2]);
        self.reference = self
            .reference
            .saturating_sub((self.reference >> 6) + 1)
            .max(REFERENCE_FLOOR)
            .max(peak);
        // Keep the 100 ms non-retrigger window even across short quiet gaps.
        self.kick_gap = self.kick_gap.saturating_sub(1);
        if peak < MEAN_GATE {
            self.quiet = self.quiet.saturating_add(1);
            if self.quiet >= QUIET_WINDOWS {
                self.envelope = [0; 3];
                self.bass_mean = 0;
                self.last_bass = 0;
                if self.active {
                    self.active = false;
                    self.latest = Some(Bands::default());
                }
                return;
            }
            if !self.active {
                return;
            }
        } else {
            self.active = true;
            self.quiet = 0;
        }

        for (envelope, level) in self.envelope.iter_mut().zip(level) {
            *envelope = follow(*envelope, level);
        }

        let [bass, mids, highs] = level;
        // A kick is a low-band onset, not a held bass note or a loud treble hit.
        // Compare both short-edge and running bass thresholds; publish a
        // single pulse and leave its visual decay to the existing receiver.
        let excess = bass.saturating_sub(self.bass_mean + (self.bass_mean >> 2) + MEAN_GATE);
        let edge = bass.saturating_sub(self.last_bass + (self.last_bass >> 3) + MEAN_GATE / 2);
        self.bass_mean = (self.bass_mean * 7 + bass) / 8;
        self.last_bass = bass;
        let kick = if self.kick_gap == 0 && bass >= mids.max(highs) {
            let kick = normalized(excess.min(edge * 2), self.reference);
            if kick >= 24 {
                self.kick_gap = KICK_GAP_WINDOWS;
                kick
            } else {
                0
            }
        } else {
            0
        };

        self.latest = Some(Bands {
            bass: normalized(self.envelope[0], self.reference),
            mids: normalized(self.envelope[1], self.reference),
            highs: normalized(self.envelope[2], self.reference),
            kick,
        });
    }
}

#[inline]
fn follow(envelope: u32, level: u32) -> u32 {
    if level >= envelope {
        // Reach at least 75% of a rising step in one window and >93% in two.
        level - ((level - envelope) >> 2)
    } else {
        // Approach the lower target, rather than snapping down to it.
        envelope - (envelope - level).div_ceil(4)
    }
}

#[inline]
fn normalized(level: u32, reference: u32) -> u8 {
    // Even a full-scale 21-bit difference times 255 fits u32.
    ((level * 255 / reference).min(255)) as u8
}

#[cfg(test)]
#[path = "dbat_tests.rs"]
mod tests;
