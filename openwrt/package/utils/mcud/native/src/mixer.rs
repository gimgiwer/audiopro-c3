use std::ffi::CStr;
use std::io;
use std::ptr::{self, NonNull};
use std::time::{Duration, Instant};

use libc::{c_char, c_int, c_long, c_uint, c_void, pollfd};

const RAMP_TICKS: i64 = 6;
const RAMP_TICK: Duration = Duration::from_millis(20);
const FRONT_LEFT: c_int = 0;
const PCM_PLAYBACK: c_int = 0;
const PCM_NONBLOCK: c_int = 1;

pub const DUCK_CONTROLS: &[&CStr] = &[
    c"AirPlay", c"Music", c"TTS", c"Alarm", c"Timer", c"Squeeze", c"UPnP",
];

const MASTER_CURVE: [i64; 101] = [
    0, 1, 151, 239, 301, 349, 389, 423, 452, 477, 500, 521, 540, 557, 573, 588, 602, 615, 628, 639,
    651, 661, 671, 681, 690, 699, 707, 716, 724, 731, 739, 746, 753, 759, 766, 772, 778, 784, 790,
    796, 801, 806, 812, 817, 822, 827, 831, 836, 841, 845, 850, 854, 858, 862, 866, 870, 874, 878,
    882, 885, 889, 893, 896, 900, 903, 906, 910, 913, 916, 919, 923, 926, 929, 932, 935, 938, 940,
    943, 946, 949, 952, 954, 957, 960, 962, 965, 967, 970, 972, 975, 977, 980, 982, 984, 987, 989,
    991, 993, 996, 998, 1000,
];

#[link(name = "asound")]
unsafe extern "C" {
    fn snd_pcm_open(
        pcm: *mut *mut c_void,
        name: *const c_char,
        stream: c_int,
        mode: c_int,
    ) -> c_int;
    fn snd_pcm_close(pcm: *mut c_void) -> c_int;
    fn snd_mixer_open(mixer: *mut *mut c_void, mode: c_int) -> c_int;
    fn snd_mixer_attach(mixer: *mut c_void, name: *const c_char) -> c_int;
    fn snd_mixer_close(mixer: *mut c_void) -> c_int;
    fn snd_mixer_selem_register(
        mixer: *mut c_void,
        options: *mut c_void,
        class: *mut *mut c_void,
    ) -> c_int;
    fn snd_mixer_load(mixer: *mut c_void) -> c_int;
    fn snd_mixer_handle_events(mixer: *mut c_void) -> c_int;
    fn snd_mixer_poll_descriptors_count(mixer: *mut c_void) -> c_int;
    fn snd_mixer_poll_descriptors(mixer: *mut c_void, desc: *mut pollfd, space: c_uint) -> c_int;
    fn snd_mixer_selem_id_malloc(id: *mut *mut c_void) -> c_int;
    fn snd_mixer_selem_id_set_name(id: *mut c_void, name: *const c_char);
    fn snd_mixer_selem_id_free(id: *mut c_void);
    fn snd_mixer_find_selem(mixer: *mut c_void, id: *const c_void) -> *mut c_void;
    fn snd_mixer_selem_get_playback_volume_range(
        elem: *mut c_void,
        min: *mut c_long,
        max: *mut c_long,
    ) -> c_int;
    fn snd_mixer_selem_get_playback_volume(
        elem: *mut c_void,
        channel: c_int,
        volume: *mut c_long,
    ) -> c_int;
    fn snd_mixer_selem_set_playback_volume_all(elem: *mut c_void, volume: c_long) -> c_int;
}

struct Device(NonNull<c_void>);

impl Drop for Device {
    fn drop(&mut self) {
        // SAFETY: Device owns the sole ALSA mixer handle.
        unsafe {
            snd_mixer_close(self.0.as_ptr());
        }
    }
}

struct Id(NonNull<c_void>);

impl Drop for Id {
    fn drop(&mut self) {
        // SAFETY: Id owns the object allocated by snd_mixer_selem_id_malloc.
        unsafe { snd_mixer_selem_id_free(self.0.as_ptr()) };
    }
}

#[derive(Clone, Copy)]
struct Ramp {
    target: c_long,
    step: i64,
    next: Instant,
}

pub struct Mixer {
    device: Device,
    id: Id,
    ramp: Option<Ramp>,
}

impl Mixer {
    pub fn probe_pcms() -> Vec<(&'static str, io::Error)> {
        let mut errors = Vec::new();
        for name in [
            c"master",
            c"squeeze_in",
            c"spotify_in",
            c"airplay_in",
            c"upnp_in",
            c"music_in",
            c"tts_in",
            c"alarm_in",
            c"timer_in",
        ] {
            let mut pcm = ptr::null_mut();
            // SAFETY: pcm points to writable storage and name is NUL terminated.
            let result =
                unsafe { snd_pcm_open(&mut pcm, name.as_ptr(), PCM_PLAYBACK, PCM_NONBLOCK) };
            if let Err(error) = check(result) {
                errors.push((name.to_str().expect("PCM name is ASCII"), error));
            } else if !pcm.is_null() {
                // SAFETY: successful snd_pcm_open returned a unique handle.
                unsafe {
                    snd_pcm_close(pcm);
                }
            }
        }
        errors
    }

    pub fn open() -> io::Result<Self> {
        let mut device = ptr::null_mut();
        let mut id = ptr::null_mut();
        // SAFETY: device and id are writable ALSA handle out parameters.
        unsafe {
            check(snd_mixer_open(&mut device, 0))?;
            let device = Device(nonnull(device)?);
            check(snd_mixer_attach(device.0.as_ptr(), c"default".as_ptr()))?;
            check(snd_mixer_selem_register(
                device.0.as_ptr(),
                ptr::null_mut(),
                ptr::null_mut(),
            ))?;
            check(snd_mixer_load(device.0.as_ptr()))?;
            check(snd_mixer_selem_id_malloc(&mut id))?;
            Ok(Self {
                device,
                id: Id(nonnull(id)?),
                ramp: None,
            })
        }
    }

    pub fn poll_fds(&self) -> io::Result<Vec<pollfd>> {
        // SAFETY: device owns the initialized handle for the duration of both calls.
        let count = unsafe { snd_mixer_poll_descriptors_count(self.device.0.as_ptr()) };
        check(count)?;
        if count == 0 {
            return Ok(Vec::new());
        }
        let mut desc = vec![
            pollfd {
                fd: -1,
                events: 0,
                revents: 0
            };
            count as usize
        ];
        // SAFETY: desc's allocated length is count and ALSA writes at most count descriptors.
        let used = unsafe {
            snd_mixer_poll_descriptors(self.device.0.as_ptr(), desc.as_mut_ptr(), count as c_uint)
        };
        check(used)?;
        desc.truncate(used as usize);
        Ok(desc)
    }

    pub fn handle_events(&mut self) -> io::Result<()> {
        // SAFETY: device owns a valid handle and mutable access serializes calls.
        check(unsafe { snd_mixer_handle_events(self.device.0.as_ptr()) })
    }

    fn elem(&mut self, name: &CStr) -> io::Result<NonNull<c_void>> {
        // SAFETY: id and mixer are live ALSA handles, and name is NUL terminated.
        let elem = unsafe {
            snd_mixer_selem_id_set_name(self.id.0.as_ptr(), name.as_ptr());
            snd_mixer_find_selem(self.device.0.as_ptr(), self.id.0.as_ptr())
        };
        NonNull::new(elem)
            .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "ALSA control missing"))
    }

    pub fn get_pct(&mut self, name: &CStr) -> io::Result<u8> {
        let element = self.elem(name)?;
        let (min, max) = range(element)?;
        let value = get_raw(element)?.clamp(min, max);
        Ok(
            (((raw64(value) - raw64(min)) * 100 + (raw64(max) - raw64(min)) / 2)
                / (raw64(max) - raw64(min))) as u8,
        )
    }

    pub fn set_pct(&mut self, name: &CStr, pct: u8) -> io::Result<()> {
        let element = self.elem(name)?;
        let (min, max) = range(element)?;
        let value =
            (raw64(min) + (raw64(max) - raw64(min)) * i64::from(pct.min(100)) / 100) as c_long;
        set_raw(element, value)
    }

    pub fn get_master(&mut self) -> io::Result<u8> {
        let elem = self.elem(c"Master")?;
        let (min, max) = range(elem)?;
        let value = get_raw(elem)?;
        Ok(raw_to_pct(raw64(value), raw64(min), raw64(max)))
    }

    pub fn step_master(&mut self, current: u8, steps: i32) -> io::Result<u8> {
        let elem = self.elem(c"Master")?;
        let (min, max) = range(elem)?;
        Ok(step_pct(current, steps, raw64(min), raw64(max)))
    }

    pub fn set_master(&mut self, pct: u8) -> io::Result<()> {
        self.ramp = None;
        let elem = self.elem(c"Master")?;
        let (min, max) = range(elem)?;
        set_raw(elem, pct_to_raw(pct, raw64(min), raw64(max)) as c_long)
    }

    pub fn ramp_master(&mut self, pct: u8, now: Instant) -> io::Result<()> {
        let elem = self.elem(c"Master")?;
        let (min, max) = range(elem)?;
        let target = pct_to_raw(pct, raw64(min), raw64(max)) as c_long;
        if self.ramp.is_some_and(|ramp| ramp.target == target) {
            return Ok(());
        }
        self.ramp = None;
        let Ok(current) = get_raw(elem) else {
            return set_raw(elem, target);
        };
        let delta = raw64(target) - raw64(current);
        if delta == 0 {
            return Ok(());
        }
        let step = delta / RAMP_TICKS;
        self.ramp = Some(Ramp {
            target,
            step: if step == 0 { delta.signum() } else { step },
            next: now,
        });
        self.tick(now)
    }

    pub fn ramping(&self) -> bool {
        self.ramp.is_some()
    }

    pub fn next_tick(&self) -> Option<Instant> {
        self.ramp.map(|ramp| ramp.next)
    }

    pub fn tick(&mut self, now: Instant) -> io::Result<()> {
        let Some(mut ramp) = self.ramp.filter(|ramp| ramp.next <= now) else {
            return Ok(());
        };
        self.ramp = None;
        let elem = self.elem(c"Master")?;
        let current = get_raw(elem)?;
        let next = raw64(current).saturating_add(ramp.step);
        let done = if ramp.step > 0 {
            next >= raw64(ramp.target)
        } else {
            next <= raw64(ramp.target)
        };
        set_raw(elem, if done { ramp.target } else { next as c_long })?;
        if !done {
            ramp.next = now + RAMP_TICK;
            self.ramp = Some(ramp);
        }
        Ok(())
    }
}

fn range(elem: NonNull<c_void>) -> io::Result<(c_long, c_long)> {
    let (mut min, mut max) = (0, 0);
    // SAFETY: the element belongs to its still-live Mixer; both outputs are writable.
    check(unsafe { snd_mixer_selem_get_playback_volume_range(elem.as_ptr(), &mut min, &mut max) })?;
    if max <= min {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "empty ALSA playback range",
        ));
    }
    Ok((min, max))
}

fn get_raw(elem: NonNull<c_void>) -> io::Result<c_long> {
    let mut raw = 0;
    // SAFETY: element belongs to a still-live Mixer, and raw is writable.
    check(unsafe { snd_mixer_selem_get_playback_volume(elem.as_ptr(), FRONT_LEFT, &mut raw) })?;
    Ok(raw)
}

fn set_raw(elem: NonNull<c_void>, raw: c_long) -> io::Result<()> {
    // SAFETY: the element belongs to its still-live Mixer.
    check(unsafe { snd_mixer_selem_set_playback_volume_all(elem.as_ptr(), raw) })
}

// Reason: ALSA uses a 32-bit long on the target and a 64-bit long on the host.
#[allow(clippy::useless_conversion)]
fn raw64(raw: c_long) -> i64 {
    raw.into()
}

fn check(result: c_int) -> io::Result<()> {
    if result < 0 {
        Err(io::Error::from_raw_os_error(-result))
    } else {
        Ok(())
    }
}

fn nonnull(ptr: *mut c_void) -> io::Result<NonNull<c_void>> {
    NonNull::new(ptr).ok_or_else(|| io::Error::other("ALSA returned a null handle"))
}

fn pct_to_raw(pct: u8, min: i64, max: i64) -> i64 {
    min + ((i128::from(max) - i128::from(min))
        * i128::from(MASTER_CURVE[usize::from(pct.min(100))])
        + 500)
        .div_euclid(1000) as i64
}

fn raw_to_pct(value: i64, min: i64, max: i64) -> u8 {
    if value <= min {
        return 0;
    }
    if value >= max {
        return 100;
    }
    let width = i128::from(max) - i128::from(min);
    let value = ((i128::from(value) - i128::from(min)) * 1000 + width / 2) / width;
    if value == 0 {
        return 0;
    }
    MASTER_CURVE
        .iter()
        .enumerate()
        .skip(1)
        .min_by_key(|(_, raw)| (i128::from(**raw) - value).abs())
        .map_or(0, |(pct, _)| pct as u8)
}

fn step_pct(current: u8, steps: i32, min: i64, max: i64) -> u8 {
    if steps == 0 {
        return current;
    }
    let step = (i128::from(max) - i128::from(min) + 8) / 16;
    let raw = i128::from(pct_to_raw(current, min, max)) + step * i128::from(steps);
    let pct = raw_to_pct(raw.clamp(i128::from(min), i128::from(max)) as i64, min, max);
    if pct == current {
        current.saturating_add_signed(steps.signum() as i8).min(100)
    } else {
        pct
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn master_key_steps_are_clamped_and_cannot_round_to_the_same_position() {
        assert_eq!(step_pct(0, 1, 0, 1000), 1);
        assert_eq!(step_pct(100, 1, 0, 1000), 100);
        assert_eq!(step_pct(1, -1, 0, 1000), 0);
        assert_eq!(step_pct(50, 0, 0, 1000), 50);
        assert_eq!(step_pct(50, 1, 0, 1000), 67);
        assert_eq!(step_pct(50, -1, 0, 1000), 37);
        assert_eq!(step_pct(50, i32::MAX, 0, 1000), 100);
        assert_eq!(step_pct(50, i32::MIN, 0, 1000), 0);
    }

    #[test]
    fn master_curve_keeps_one_percent_audible_and_full_volume_unity() {
        assert_eq!(pct_to_raw(0, 0, 1000), 0);
        assert_eq!(pct_to_raw(1, 0, 1000), 1);
        assert_eq!(pct_to_raw(25, 0, 1000), 699);
        assert_eq!(pct_to_raw(50, 0, 1000), 850);
        assert_eq!(pct_to_raw(100, 0, 1000), 1000);
        assert_eq!(raw_to_pct(0, 0, 1000), 0);
        assert_eq!(raw_to_pct(1, 0, 1000), 1);
        assert_eq!(raw_to_pct(857, 0, 1000), 52);
        assert_eq!(raw_to_pct(799, -100, 900), 63);
        assert_eq!(pct_to_raw(100, -100, 900), 900);
    }
}
