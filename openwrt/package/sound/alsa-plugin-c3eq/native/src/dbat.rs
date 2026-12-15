//! Stereo S32_LE to 50 Hz DBAT level vectors. No PCM leaves this module.

const ANALYSIS_HZ: u32 = 50;
const STATS_STRIDE: u8 = 8;
const INPUT_SHIFT: u32 = 12;
const DC_SHIFT: u32 = 9;
const BASS_SHIFT: u32 = 5;
const MID_SHIFT: u32 = 2;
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

#[derive(Default)]
struct Channel {
    dc: i32,
    bass: i32,
    mids: i32,
}

impl Channel {
    #[inline]
    fn push(&mut self, pcm: i32) -> [u32; 3] {
        let x = pcm >> INPUT_SHIFT;
        // The small DC pole keeps offset below the bass range.
        self.dc += (x - self.dc) >> DC_SHIFT;
        self.bass += (x - self.bass) >> BASS_SHIFT;
        self.mids += (x - self.mids) >> MID_SHIFT;
        [
            self.bass.abs_diff(self.dc),
            self.mids.abs_diff(self.bass),
            x.abs_diff(self.mids),
        ]
    }
}

pub(crate) struct Detector {
    channels: [Channel; 2],
    frames: u16,
    frames_per_window: u16,
    phase: u8,
    samples: u16,
    sum: [u32; 3],
    live_input: bool,
    envelope: [u32; 3],
    reference: u32,
    bass_mean: u32,
    kick_gap: u8,
    quiet: u8,
    active: bool,
    latest: Option<Bands>,
}

impl Detector {
    pub(crate) fn new(rate: u32) -> Option<Self> {
        if !matches!(rate, 44_100 | 48_000) {
            return None;
        }
        Some(Self {
            channels: [Channel::default(), Channel::default()],
            frames: 0,
            frames_per_window: (rate / ANALYSIS_HZ) as u16,
            phase: 0,
            samples: 0,
            sum: [0; 3],
            live_input: false,
            envelope: [0; 3],
            reference: REFERENCE_FLOOR,
            bass_mean: 0,
            kick_gap: 0,
            quiet: 0,
            active: false,
            latest: None,
        })
    }

    #[inline]
    pub(crate) fn feed(&mut self, left: i32, right: i32) {
        self.live_input |=
            ((left.unsigned_abs() | right.unsigned_abs()) >> INPUT_SHIFT) >= MEAN_GATE;
        let [l, r] = &mut self.channels;
        let l = l.push(left);
        let r = r.push(right);

        self.phase = (self.phase + 1) & (STATS_STRIDE - 1);
        if self.phase == 0 {
            self.samples += 1;
            // Rectify each channel before mixing so antiphase stereo still lights up.
            for band in 0..3 {
                self.sum[band] += l[band] + r[band];
            }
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
        let divisor = u32::from(self.samples) * 2;
        // At most 120 observations of two 20-bit samples fit each accumulator.
        let level = self.sum.map(|sum| sum / divisor);
        self.sum = [0; 3];
        self.samples = 0;
        self.frames = 0;

        let peak = level[0].max(level[1]).max(level[2]);
        self.reference = self
            .reference
            .saturating_sub((self.reference >> 6) + 1)
            .max(REFERENCE_FLOOR)
            .max(peak);
        let live_input = core::mem::take(&mut self.live_input);
        if peak < MEAN_GATE || !live_input {
            self.quiet = self.quiet.saturating_add(1);
            if self.quiet >= QUIET_WINDOWS {
                self.envelope = [0; 3];
                self.bass_mean = 0;
                self.kick_gap = 0;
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
            *envelope = level.max(envelope.saturating_sub((*envelope >> 2) + 1));
        }
        let excess = level[0].saturating_sub(self.bass_mean + (self.bass_mean >> 2) + MEAN_GATE);
        self.bass_mean = (self.bass_mean * 7 + level[0]) / 8;
        self.kick_gap = self.kick_gap.saturating_sub(1);
        let kick = if self.kick_gap == 0 && peak >= MEAN_GATE {
            let kick = normalized(excess, self.reference);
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
fn normalized(level: u32, reference: u32) -> u8 {
    // At most a full-scale 20-bit difference, so the numerator fits u32.
    ((level * 255 / reference).min(255)) as u8
}

#[cfg(test)]
#[path = "dbat_tests.rs"]
mod tests;
