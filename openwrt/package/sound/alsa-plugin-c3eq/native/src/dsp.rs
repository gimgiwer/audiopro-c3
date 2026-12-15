use core::f64::consts::PI;
use core::ffi::{c_char, c_long};

pub(crate) const MAX_CHANNELS: usize = 8;
const MAX_SECTIONS: usize = 8;
const QBITS: u32 = 24;
const QONE: i32 = 1 << QBITS;
const QMAX: i32 = 8 << QBITS;
const MAX_CONFIG_LINE: usize = 159;

#[derive(Clone, Copy)]
enum Kind {
    Peak,
    LowShelf,
    HighShelf,
    HighPass,
    LowPass,
}

#[derive(Clone, Copy)]
struct Spec {
    kind: Kind,
    freq: f64,
    q: f64,
    gain: f64,
}

#[derive(Clone, Copy, Default)]
struct History {
    x1: i32,
    x2: i32,
    y1: i32,
    y2: i32,
}

#[derive(Clone, Copy, Default)]
struct Section {
    b0: i32,
    b1: i32,
    b2: i32,
    a1: i32,
    a2: i32,
    history: [History; MAX_CHANNELS],
}

pub(crate) struct Eq {
    sections: [Section; MAX_SECTIONS],
    count: usize,
    pre: i32,
    channels: usize,
}

impl Default for Eq {
    fn default() -> Self {
        Self {
            sections: [Section::default(); MAX_SECTIONS],
            count: 0,
            pre: QONE,
            channels: 0,
        }
    }
}

impl Eq {
    pub(crate) fn configure(&mut self, text: &str, sample_rate: u32, channels: u32) {
        self.count = 0;
        self.pre = QONE;
        self.channels = 0;
        if sample_rate == 0 || !(1..=MAX_CHANNELS as u32).contains(&channels) {
            return;
        }
        self.channels = channels as usize;

        let mut bypass = false;
        let mut preamp_db = 0.0;
        let mut specs = [None; MAX_SECTIONS];
        let mut requested = 0;
        for line in text.lines() {
            if line.len() > MAX_CONFIG_LINE {
                continue;
            }
            let mut fields = line.split_ascii_whitespace();
            let Some(name) = fields.next() else {
                continue;
            };
            let Some(a) = fields.next().and_then(number) else {
                continue;
            };
            let kind = match name {
                "bypass" => {
                    bypass = a != 0.0;
                    continue;
                }
                "preamp" => {
                    preamp_db = a;
                    continue;
                }
                "peak" => Kind::Peak,
                "lowshelf" => Kind::LowShelf,
                "highshelf" => Kind::HighShelf,
                "highpass" => Kind::HighPass,
                "lowpass" => Kind::LowPass,
                _ => continue,
            };
            if requested >= MAX_SECTIONS {
                continue;
            }
            let Some(q) = fields.next().and_then(number) else {
                continue;
            };
            let gain = match fields.next() {
                None => 0.0,
                Some(word) if word.starts_with('#') => 0.0,
                Some(word) => {
                    let Some(gain) = number(word) else {
                        continue;
                    };
                    gain
                }
            };
            specs[requested] = Some(Spec {
                kind,
                freq: a,
                q,
                gain,
            });
            requested += 1;
        }
        if bypass {
            return;
        }
        let pre = to_q(pow10(preamp_db / 20.0));
        if pre != 0 {
            self.pre = pre;
        }
        for spec in specs.iter().flatten() {
            if let Some(section) = design(spec, sample_rate) {
                self.sections[self.count] = section;
                self.count += 1;
            }
        }
    }

    pub(crate) fn is_active(&self) -> bool {
        self.count != 0
    }

    #[inline]
    pub(crate) fn sample(&mut self, channel: usize, sample: i32) -> i32 {
        if channel >= self.channels || !self.is_active() {
            return sample;
        }
        let mut x = sat((i64::from(sample) * i64::from(self.pre)) >> QBITS);
        for f in &mut self.sections[..self.count] {
            let history = &mut f.history[channel];
            // Five products are bounded by 5 * QMAX * 2^31.
            let acc = i64::from(f.b0) * i64::from(x)
                + i64::from(f.b1) * i64::from(history.x1)
                + i64::from(f.b2) * i64::from(history.x2)
                - i64::from(f.a1) * i64::from(history.y1)
                - i64::from(f.a2) * i64::from(history.y2);
            let y = sat(acc >> QBITS);
            history.x2 = history.x1;
            history.x1 = x;
            history.y2 = history.y1;
            history.y1 = y;
            x = y;
        }
        x
    }
}

fn number(word: &str) -> Option<f64> {
    if word.is_empty() || word.len() > MAX_CONFIG_LINE {
        return None;
    }
    // Use the C numeric locale, like legacy sscanf. The firmware runs in C locale.
    let mut buffer = [0; MAX_CONFIG_LINE + 1];
    buffer[..word.len()].copy_from_slice(word.as_bytes());
    let ptr = buffer.as_ptr().cast::<c_char>();
    let terminator = ptr.wrapping_add(word.len());
    let mut end = core::ptr::null_mut();
    // SAFETY: ptr points to a NUL-terminated buffer and end is writable.
    let parsed = unsafe { strtod(ptr, &mut end) };
    (end.cast_const() == terminator && parsed.is_finite()).then_some(parsed)
}

fn to_q(value: f64) -> i32 {
    let scaled = value * f64::from(QONE);
    if !(-f64::from(QMAX)..=f64::from(QMAX)).contains(&scaled) {
        return 0;
    }
    // SAFETY: finite, in-range input for lrint on both MIPS32 and the host.
    unsafe { lrint(scaled) as i32 }
}

unsafe extern "C" {
    fn strtod(text: *const c_char, end: *mut *mut c_char) -> f64;
}

#[link(name = "m")]
unsafe extern "C" {
    fn pow(base: f64, exponent: f64) -> f64;
    fn sin(x: f64) -> f64;
    fn cos(x: f64) -> f64;
    fn sqrt(x: f64) -> f64;
    fn lrint(x: f64) -> c_long;
}

fn pow10(exponent: f64) -> f64 {
    // SAFETY: libm's floating-point functions take only values, no pointers.
    unsafe { pow(10.0, exponent) }
}

fn design(spec: &Spec, rate: u32) -> Option<Section> {
    let w0 = 2.0 * PI * spec.freq / f64::from(rate);
    if spec.freq <= 0.0 || w0 >= PI * 0.98 {
        return None;
    }
    // SAFETY: w0 is finite and passed by value.
    let (cs, sn) = unsafe { (cos(w0), sin(w0)) };
    let q = if spec.q > 0.01 { spec.q } else { 0.707 };
    let alpha = sn / (2.0 * q);

    let (b0, b1, b2, a0, a1, a2) = match spec.kind {
        Kind::Peak => {
            let a = pow10(spec.gain / 40.0);
            (
                1.0 + alpha * a,
                -2.0 * cs,
                1.0 - alpha * a,
                1.0 + alpha / a,
                -2.0 * cs,
                1.0 - alpha / a,
            )
        }
        Kind::LowShelf => {
            let a = pow10(spec.gain / 40.0);
            // SAFETY: sqrt takes only a value. Nonfinite results are rejected below.
            let sq = 2.0 * unsafe { sqrt(a) } * alpha;
            (
                a * ((a + 1.0) - (a - 1.0) * cs + sq),
                2.0 * a * ((a - 1.0) - (a + 1.0) * cs),
                a * ((a + 1.0) - (a - 1.0) * cs - sq),
                (a + 1.0) + (a - 1.0) * cs + sq,
                -2.0 * ((a - 1.0) + (a + 1.0) * cs),
                (a + 1.0) + (a - 1.0) * cs - sq,
            )
        }
        Kind::HighShelf => {
            let a = pow10(spec.gain / 40.0);
            // SAFETY: sqrt takes only a value. Nonfinite results are rejected below.
            let sq = 2.0 * unsafe { sqrt(a) } * alpha;
            (
                a * ((a + 1.0) + (a - 1.0) * cs + sq),
                -2.0 * a * ((a - 1.0) + (a + 1.0) * cs),
                a * ((a + 1.0) + (a - 1.0) * cs - sq),
                (a + 1.0) - (a - 1.0) * cs + sq,
                2.0 * ((a - 1.0) - (a + 1.0) * cs),
                (a + 1.0) - (a - 1.0) * cs - sq,
            )
        }
        Kind::HighPass => (
            (1.0 + cs) / 2.0,
            -(1.0 + cs),
            (1.0 + cs) / 2.0,
            1.0 + alpha,
            -2.0 * cs,
            1.0 - alpha,
        ),
        Kind::LowPass => (
            (1.0 - cs) / 2.0,
            1.0 - cs,
            (1.0 - cs) / 2.0,
            1.0 + alpha,
            -2.0 * cs,
            1.0 - alpha,
        ),
    };
    let normalized = [b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0];
    if normalized.iter().any(|coef| !coef.is_finite()) {
        return None;
    }
    let [b0, b1, b2, a1, a2] = normalized.map(to_q);
    Some(Section {
        b0,
        b1,
        b2,
        a1,
        a2,
        ..Section::default()
    })
}

#[inline]
fn sat(value: i64) -> i32 {
    value.clamp(i64::from(i32::MIN), i64::from(i32::MAX)) as i32
}

#[cfg(test)]
#[path = "dsp_tests.rs"]
mod tests;
