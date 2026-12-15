#![cfg_attr(not(test), no_std)]

#[cfg(feature = "dbat-tap")]
mod dbat;
mod dsp;
#[cfg(feature = "dbat-tap")]
mod tap;

use core::ffi::{CStr, c_char, c_int, c_long, c_uint, c_ulong, c_void};
use core::mem::{MaybeUninit, size_of};
use core::ptr;
use core::str;

use dsp::{Eq, MAX_CHANNELS};

const VERSION: c_uint = 0x010002;
const S32_LE: c_uint = 10;
const HW_FORMAT: c_int = 0;
const HW_CHANNELS: c_int = 1;
const CONFIG_LIMIT: usize = 8192;

#[cfg(not(test))]
#[panic_handler]
fn abort(_: &core::panic::PanicInfo<'_>) -> ! {
    // SAFETY: abort never unwinds into ALSA.
    unsafe { libc::abort() }
}

#[repr(C)]
struct Pcm {
    private: [u8; 0],
}

#[repr(C)]
struct Config {
    private: [u8; 0],
}

#[repr(C)]
struct Extplug {
    version: c_uint,
    name: *const c_char,
    callback: *const Callbacks,
    private_data: *mut c_void,
    pcm: *mut Pcm,
    stream: c_int,
    format: c_int,
    subformat: c_int,
    channels: c_uint,
    rate: c_uint,
    slave_format: c_int,
    slave_subformat: c_int,
    slave_channels: c_uint,
}

#[derive(Clone, Copy)]
#[repr(C)]
struct Area {
    addr: *mut u8,
    first: c_uint,
    step: c_uint,
}

type Transfer = unsafe extern "C" fn(
    *mut Extplug,
    *const Area,
    c_ulong,
    *const Area,
    c_ulong,
    c_ulong,
) -> c_long;
type Hook = unsafe extern "C" fn(*mut Extplug) -> c_int;
type AuxHook = unsafe extern "C" fn(*mut Extplug, *mut c_void) -> c_int;

#[repr(C)]
struct Callbacks {
    transfer: Option<Transfer>,
    close: Option<Hook>,
    hw_params: Option<AuxHook>,
    hw_free: Option<Hook>,
    dump: Option<unsafe extern "C" fn(*mut Extplug, *mut c_void)>,
    init: Option<Hook>,
    query_chmaps: Option<unsafe extern "C" fn(*mut Extplug) -> *mut *mut c_void>,
    get_chmap: Option<unsafe extern "C" fn(*mut Extplug) -> *mut c_void>,
    set_chmap: Option<unsafe extern "C" fn(*mut Extplug, *const c_void) -> c_int>,
}

// OpenWrt 23.05.5 ALSA 1.2.9 header layout checked with the target GCC.
const _: () = {
    use core::mem::{align_of, offset_of};

    let pointer = size_of::<usize>();
    let (size, callback, private, pcm, channels, rate, slave) = if pointer == 4 {
        (52, 8, 12, 16, 32, 36, 48)
    } else {
        (72, 16, 24, 32, 52, 56, 68)
    };
    assert!(size_of::<Extplug>() == size);
    assert!(align_of::<Extplug>() == pointer);
    assert!(offset_of!(Extplug, callback) == callback);
    assert!(offset_of!(Extplug, private_data) == private);
    assert!(offset_of!(Extplug, pcm) == pcm);
    assert!(offset_of!(Extplug, channels) == channels);
    assert!(offset_of!(Extplug, rate) == rate);
    assert!(offset_of!(Extplug, slave_channels) == slave);
    assert!(size_of::<Callbacks>() == 9 * pointer);
    assert!(offset_of!(Callbacks, init) == 5 * pointer);
    assert!(offset_of!(Callbacks, set_chmap) == 8 * pointer);
    assert!(size_of::<Area>() == pointer + 8);
    assert!(offset_of!(Area, first) == pointer);
    assert!(offset_of!(Area, step) == pointer + 4);
};

#[link(name = "c")]
unsafe extern "C" {}

#[link(name = "asound")]
unsafe extern "C" {
    fn snd_config_iterator_first(config: *const Config) -> *mut c_void;
    fn snd_config_iterator_next(iter: *const c_void) -> *mut c_void;
    fn snd_config_iterator_end(config: *const Config) -> *mut c_void;
    fn snd_config_iterator_entry(iter: *const c_void) -> *mut Config;
    fn snd_config_get_id(config: *const Config, value: *mut *const c_char) -> c_int;
    fn snd_config_get_string(config: *const Config, value: *mut *const c_char) -> c_int;
    fn snd_pcm_extplug_create(
        ext: *mut Extplug,
        name: *const c_char,
        root: *mut Config,
        slave: *mut Config,
        stream: c_int,
        mode: c_int,
    ) -> c_int;
    fn snd_pcm_extplug_delete(ext: *mut Extplug) -> c_int;
    fn snd_pcm_extplug_set_param_list(
        ext: *mut Extplug,
        kind: c_int,
        count: c_uint,
        values: *const c_uint,
    ) -> c_int;
    fn snd_pcm_extplug_set_slave_param_list(
        ext: *mut Extplug,
        kind: c_int,
        count: c_uint,
        values: *const c_uint,
    ) -> c_int;
    fn snd_pcm_extplug_set_param_minmax(
        ext: *mut Extplug,
        kind: c_int,
        min: c_uint,
        max: c_uint,
    ) -> c_int;
    fn snd_pcm_extplug_set_slave_param_minmax(
        ext: *mut Extplug,
        kind: c_int,
        min: c_uint,
        max: c_uint,
    ) -> c_int;
    fn snd_pcm_extplug_set_param_link(ext: *mut Extplug, kind: c_int, keep_link: c_int) -> c_int;
}

struct Plugin {
    ext: Extplug,
    path: *mut c_char,
    eq: Eq,
    #[cfg(feature = "dbat-tap")]
    tap_only: bool,
    #[cfg(feature = "dbat-tap")]
    tap: Option<tap::Tap>,
}

static CALLBACKS: Callbacks = Callbacks {
    transfer: Some(transfer),
    close: Some(close),
    hw_params: None,
    hw_free: None,
    dump: None,
    init: Some(init),
    query_chmaps: None,
    get_chmap: None,
    set_chmap: None,
};

fn read_config(path: *const c_char, buf: &mut [u8; CONFIG_LIMIT + 1]) -> &str {
    // SAFETY: Plugin owns path, a NUL-terminated copy of ALSA's config string.
    let fd = unsafe { libc::open(path, libc::O_RDONLY | libc::O_CLOEXEC | libc::O_NONBLOCK) };
    if fd < 0 {
        return "";
    }
    let mut stat: MaybeUninit<libc::stat> = MaybeUninit::uninit();
    // SAFETY: fstat initializes stat on success. A FIFO cannot block the prepare callback.
    let regular = unsafe {
        libc::fstat(fd, stat.as_mut_ptr()) == 0
            && stat.assume_init().st_mode & libc::S_IFMT == libc::S_IFREG
    };
    let mut len = 0;
    let mut okay = regular;
    while okay && len <= CONFIG_LIMIT {
        let rest = &mut buf[len..];
        // SAFETY: fd is live and rest is a writable region.
        let n = unsafe { libc::read(fd, rest.as_mut_ptr().cast(), rest.len()) };
        if n <= 0 {
            okay = n == 0;
            break;
        }
        len += n as usize;
    }
    // SAFETY: fd was opened here, and now owns no further reads.
    unsafe { libc::close(fd) };
    if okay && len <= CONFIG_LIMIT {
        str::from_utf8(&buf[..len]).unwrap_or_default()
    } else {
        ""
    }
}

unsafe extern "C" fn init(ext: *mut Extplug) -> c_int {
    // SAFETY: ALSA holds the extplug; callbacks have exclusive access to its DSP state.
    let (plugin, rate, channels) = unsafe {
        (
            (*ext).private_data.cast::<Plugin>(),
            (*ext).rate,
            (*ext).channels,
        )
    };
    if channels == 0 || channels > MAX_CHANNELS as c_uint {
        return -libc::EINVAL;
    }
    // SAFETY: this callback owns the plugin until it returns.
    #[cfg(feature = "dbat-tap")]
    unsafe {
        if (*plugin).tap_only {
            (*plugin).tap = if channels == 2 {
                tap::Tap::open(rate)
            } else {
                None
            };
            return 0;
        }
    }
    let mut buf = [0; CONFIG_LIMIT + 1];
    // SAFETY: Plugin owns the path and is alive until ALSA invokes close after init.
    unsafe {
        let text = read_config((*plugin).path, &mut buf);
        (*plugin).eq.configure(text, rate, channels);
    }
    0
}

unsafe fn drop_plugin(plugin: *mut Plugin) {
    // SAFETY: caller releases the original allocation exactly once.
    unsafe {
        libc::free((*plugin).path.cast());
        ptr::drop_in_place(plugin);
        libc::free(plugin.cast());
    }
}

unsafe extern "C" fn close(ext: *mut Extplug) -> c_int {
    // SAFETY: only ALSA invokes close after taking ownership; callbacks have ended.
    unsafe { drop_plugin((*ext).private_data.cast()) };
    0
}

#[derive(Clone, Copy)]
struct Span {
    addr: *mut u8,
    stride: usize,
}

fn span(area: Area, offset: usize, frames: usize) -> Option<Span> {
    if area.addr.is_null()
        || !area.first.is_multiple_of(8)
        || !area.step.is_multiple_of(8)
        || area.step < 32
    {
        return None;
    }
    let stride = (area.step / 8) as usize;
    let start = (area.first as usize / 8).checked_add(offset.checked_mul(stride)?)?;
    let end = start
        .checked_add(frames.saturating_sub(1).checked_mul(stride)?)?
        .checked_add(4)?;
    if end > isize::MAX as usize {
        return None;
    }
    Some(Span {
        addr: area.addr.wrapping_add(start),
        stride,
    })
}

unsafe extern "C" fn transfer(
    ext: *mut Extplug,
    dst: *const Area,
    dst_offset: c_ulong,
    src: *const Area,
    src_offset: c_ulong,
    count: c_ulong,
) -> c_long {
    if count == 0 {
        return 0;
    }
    let Ok(result) = c_long::try_from(count) else {
        return c_long::from(-libc::EINVAL);
    };
    // SAFETY: ALSA passes a live extplug and arrays with the negotiated channel count.
    let count_channels = unsafe { (*ext).channels as usize };
    if count_channels == 0 || count_channels > MAX_CHANNELS || src.is_null() || dst.is_null() {
        return c_long::from(-libc::EINVAL);
    }
    // SAFETY: ALSA serializes callbacks within one extplug, and owns the channel areas.
    let plugin = unsafe { &mut *(*ext).private_data.cast::<Plugin>() };
    let state = &mut plugin.eq;
    let active = state.is_active();
    #[cfg(feature = "dbat-tap")]
    let mut copied = [None; 2];
    for channel in 0..count_channels {
        // SAFETY: arrays have count_channels entries per ALSA's transfer contract.
        let (from, to) = unsafe { (*src.add(channel), *dst.add(channel)) };
        let (Some(from), Some(to)) = (
            span(from, src_offset as usize, count as usize),
            span(to, dst_offset as usize, count as usize),
        ) else {
            return c_long::from(-libc::EINVAL);
        };
        // SAFETY: ALSA owns and provides both valid sample spans; unaligned PCM is legal.
        unsafe { transfer_channel(state, active, channel, from, to, count as usize) };
        #[cfg(feature = "dbat-tap")]
        if let Some(span) = copied.get_mut(channel) {
            *span = Some(to);
        }
    }
    #[cfg(feature = "dbat-tap")]
    if let (Some(tap), [Some(left), Some(right)]) = (&mut plugin.tap, copied) {
        // SAFETY: these are the two validated ALSA spans just written by the copy.
        unsafe { tap.observe(left, right, count as usize) };
    }
    result
}

unsafe fn transfer_channel(
    state: &mut Eq,
    active: bool,
    channel: usize,
    from: Span,
    to: Span,
    count: usize,
) {
    if !active && from.stride == 4 && to.stride == 4 {
        // SAFETY: caller validated bounds; ptr::copy also handles in-place transfer.
        unsafe { ptr::copy(from.addr, to.addr, count * 4) };
        return;
    }
    let mut input = from.addr;
    let mut output = to.addr;
    for _ in 0..count {
        // SAFETY: pointers address one S32_LE sample in their ALSA-owned buffers.
        let raw = unsafe { ptr::read_unaligned(input.cast::<i32>()) };
        let raw = if active {
            state.sample(channel, i32::from_le(raw)).to_le()
        } else {
            raw
        };
        // SAFETY: output's validated stride leaves room for an S32_LE sample.
        unsafe { ptr::write_unaligned(output.cast::<i32>(), raw) };
        input = input.wrapping_add(from.stride);
        output = output.wrapping_add(to.stride);
    }
}

// libasound checks this symbol rather than a GNU ELF version definition.
#[unsafe(no_mangle)]
pub static mut __snd_pcm_c3eq_open_dlsym_pcm_001: c_char = 0;

/// # Safety
/// Called by libasound with a writable result pointer and live PCM config nodes.
#[unsafe(no_mangle)]
unsafe extern "C" fn _snd_pcm_c3eq_open(
    result: *mut *mut Pcm,
    name: *const c_char,
    root: *mut Config,
    config: *mut Config,
    stream: c_int,
    mode: c_int,
) -> c_int {
    // SAFETY: ALSA owns the same pointers required by the common entry.
    unsafe { open_plugin(result, name, root, config, stream, mode, false) }
}

#[cfg(feature = "dbat-tap")]
#[unsafe(no_mangle)]
pub static mut __snd_pcm_c3tap_open_dlsym_pcm_001: c_char = 0;

#[cfg(feature = "dbat-tap")]
#[unsafe(no_mangle)]
unsafe extern "C" fn _snd_pcm_c3tap_open(
    result: *mut *mut Pcm,
    name: *const c_char,
    root: *mut Config,
    config: *mut Config,
    stream: c_int,
    mode: c_int,
) -> c_int {
    if stream != 0 {
        return -libc::EINVAL; // Playback only; never open a recording path.
    }
    // SAFETY: ALSA owns the same pointers required by the common entry.
    unsafe { open_plugin(result, name, root, config, stream, mode, true) }
}

unsafe fn open_plugin(
    result: *mut *mut Pcm,
    name: *const c_char,
    root: *mut Config,
    config: *mut Config,
    stream: c_int,
    mode: c_int,
    tap_only: bool,
) -> c_int {
    if result.is_null() || config.is_null() {
        return -libc::EINVAL;
    }
    let mut slave = ptr::null_mut();
    let mut path = c"/etc/c3eq.conf".as_ptr();
    // SAFETY: the caller keeps the compound config and all its children alive.
    unsafe {
        let mut iter = snd_config_iterator_first(config);
        let end = snd_config_iterator_end(config);
        while iter != end {
            let item = snd_config_iterator_entry(iter);
            iter = snd_config_iterator_next(iter);
            let mut id = ptr::null();
            if snd_config_get_id(item, &mut id) < 0 || id.is_null() {
                continue;
            }
            match CStr::from_ptr(id).to_bytes() {
                b"comment" | b"type" | b"hint" => {}
                b"slave" => slave = item,
                b"conf" if !tap_only && snd_config_get_string(item, &mut path) == 0 => {}
                _ => return -libc::EINVAL,
            }
        }
        if slave.is_null() || path.is_null() {
            return -libc::EINVAL;
        }
        let plugin = libc::malloc(size_of::<Plugin>()).cast::<Plugin>();
        if plugin.is_null() {
            return -libc::ENOMEM;
        }
        let path = if tap_only {
            ptr::null_mut()
        } else {
            libc::strdup(path)
        };
        if !tap_only && path.is_null() {
            libc::free(plugin.cast());
            return -libc::ENOMEM;
        }
        ptr::write(
            plugin,
            Plugin {
                ext: Extplug {
                    version: VERSION,
                    name: if tap_only {
                        c"Audio Pro C3 beat tap".as_ptr()
                    } else {
                        c"Audio Pro C3 EQ".as_ptr()
                    },
                    callback: &CALLBACKS,
                    private_data: plugin.cast(),
                    pcm: ptr::null_mut(),
                    stream: 0,
                    format: 0,
                    subformat: 0,
                    channels: 0,
                    rate: 0,
                    slave_format: 0,
                    slave_subformat: 0,
                    slave_channels: 0,
                },
                path,
                eq: Eq::default(),
                #[cfg(feature = "dbat-tap")]
                tap_only,
                #[cfg(feature = "dbat-tap")]
                tap: None,
            },
        );
        let ext = &raw mut (*plugin).ext;
        let error = snd_pcm_extplug_create(ext, name, root, slave, stream, mode);
        if error < 0 {
            drop_plugin(plugin);
            return error;
        }
        let max_channels = MAX_CHANNELS as c_uint;
        let constraints = [
            snd_pcm_extplug_set_param_list(ext, HW_FORMAT, 1, &S32_LE),
            snd_pcm_extplug_set_slave_param_list(ext, HW_FORMAT, 1, &S32_LE),
            snd_pcm_extplug_set_param_minmax(ext, HW_CHANNELS, 1, max_channels),
            snd_pcm_extplug_set_slave_param_minmax(ext, HW_CHANNELS, 1, max_channels),
            snd_pcm_extplug_set_param_link(ext, HW_CHANNELS, 1),
        ];
        for rc in constraints {
            if rc < 0 {
                snd_pcm_extplug_delete(ext);
                return rc;
            }
        }
        *result = (*ext).pcm;
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bypass_preserves_unaligned_interleaved_s32le() {
        let mut eq = Eq::default();
        let mut src = [0_u8; 40];
        let mut dst = [0xAA_u8; 40];
        src[1..5].copy_from_slice(&0x1234_5678_i32.to_le_bytes());
        src[9..13].copy_from_slice(&(-2_i32).to_le_bytes());
        let src_area = Area {
            addr: src.as_mut_ptr(),
            first: 8,
            step: 64,
        };
        let dst_area = Area {
            addr: dst.as_mut_ptr(),
            first: 16,
            step: 64,
        };
        let src_area = span(src_area, 0, 2).unwrap();
        let dst_area = span(dst_area, 1, 2).unwrap();
        // SAFETY: both areas above point into these stack buffers.
        unsafe { transfer_channel(&mut eq, false, 1, src_area, dst_area, 2) };
        assert_eq!(&dst[10..14], &0x1234_5678_i32.to_le_bytes());
        assert_eq!(&dst[18..22], &(-2_i32).to_le_bytes());
        assert_eq!(dst[14..18], [0xAA; 4]);
    }

    #[test]
    fn rejects_bad_geometry() {
        let area = Area {
            addr: ptr::dangling_mut(),
            first: 0,
            step: 31,
        };
        assert!(span(area, 0, 2).is_none());
        let area = Area { step: 32, ..area };
        assert!(span(area, usize::MAX, 1).is_none());
        assert!(span(area, 0, usize::MAX).is_none());
    }
}
