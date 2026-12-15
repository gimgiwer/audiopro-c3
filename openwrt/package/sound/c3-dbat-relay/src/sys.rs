use core::{
    ffi::{CStr, c_char, c_int, c_void},
    mem::{MaybeUninit, size_of},
    ptr,
    sync::atomic::{AtomicBool, Ordering},
};

use crate::policy::{LEN, Relay, local_ipv4, port};

const SOURCE: &CStr = c"/tmp/mcud-source.live";
const ROOT: &CStr = c"/tmp/c3-dbat";
const INGRESS: &CStr = c"/tmp/c3-dbat/frames";
const NAME: &CStr = c"frames";
const LOCK: &CStr = c"relay.lock";
const DEFAULT_PORT: u16 = 5569;
const MAX_DRAIN: usize = 64;
static RX_BUFFER: c_int = 2048;

static STOP: AtomicBool = AtomicBool::new(false);

extern "C" fn stop(_: c_int) {
    STOP.store(true, Ordering::Relaxed);
}

struct Fd(c_int);

impl Fd {
    fn new(raw: c_int) -> Option<Self> {
        (raw >= 0).then(|| Self(raw))
    }
}

impl Drop for Fd {
    fn drop(&mut self) {
        // SAFETY: only this Fd closes its descriptor.
        unsafe { libc::close(self.0) };
    }
}

struct Ingress {
    socket: Fd,
    dir: Fd,
    _lease: Fd,
}

impl Ingress {
    fn open() -> Option<Self> {
        // SAFETY: fixed pathname, existing directory ownership is checked below.
        unsafe { libc::mkdir(ROOT.as_ptr(), 0o700) };
        // SAFETY: only open a real directory, not a symlink.
        let dir = Fd::new(unsafe {
            libc::open(
                ROOT.as_ptr(),
                libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_RDONLY | libc::O_CLOEXEC,
            )
        })?;
        let info = stat(&dir)?;
        // SAFETY: geteuid reads process metadata only.
        let uid = unsafe { libc::geteuid() };
        if info.st_uid != uid || info.st_mode & 0o777 != 0o700 {
            return None;
        }

        // SAFETY: current uid owns this private directory.
        let lease = Fd::new(unsafe {
            libc::openat(
                dir.0,
                LOCK.as_ptr(),
                libc::O_CREAT | libc::O_RDWR | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                0o600,
            )
        })?;
        let info = stat(&lease)?;
        if info.st_uid != uid || info.st_mode & libc::S_IFMT != libc::S_IFREG {
            return None;
        }
        // SAFETY: only one relay may bind or clean up NAME at a time.
        if unsafe { libc::flock(lease.0, libc::LOCK_EX | libc::LOCK_NB) } != 0 {
            return None;
        }

        let mut old = MaybeUninit::uninit();
        // SAFETY: fstatat initializes old when the named entry exists.
        if unsafe {
            libc::fstatat(
                dir.0,
                NAME.as_ptr(),
                old.as_mut_ptr(),
                libc::AT_SYMLINK_NOFOLLOW,
            )
        } == 0
        {
            // SAFETY: successful fstatat.
            let old = unsafe { old.assume_init() };
            // SAFETY: unlink only a stale socket owned by this uid under the lease.
            if old.st_uid != uid
                || old.st_mode & libc::S_IFMT != libc::S_IFSOCK
                || unsafe { libc::unlinkat(dir.0, NAME.as_ptr(), 0) } != 0
            {
                return None;
            }
        }

        let socket = datagram(libc::AF_UNIX)?;
        // SAFETY: zero is a valid initialization for sockaddr_un.
        let mut addr: libc::sockaddr_un = unsafe { core::mem::zeroed() };
        addr.sun_family = libc::AF_UNIX as libc::sa_family_t;
        let name = INGRESS.to_bytes_with_nul();
        for (byte, field) in name.iter().zip(&mut addr.sun_path) {
            *field = *byte as c_char;
        }
        // SAFETY: the live AF_UNIX socket receives a valid sockaddr and integer optval.
        let bound = unsafe {
            libc::setsockopt(
                socket.0,
                libc::SOL_SOCKET,
                libc::SO_RCVBUF,
                (&raw const RX_BUFFER).cast(),
                size_of::<c_int>() as _,
            );
            libc::bind(socket.0, (&raw const addr).cast(), size_of_val(&addr) as _)
        };
        if bound != 0 {
            return None;
        }
        let ingress = Self {
            socket,
            dir,
            _lease: lease,
        };
        // SAFETY: owned socket under the private directory we hold.
        if unsafe { libc::chmod(INGRESS.as_ptr(), 0o600) } != 0 {
            return None;
        }
        Some(ingress)
    }

    fn preview_receipt(&self, name: &CStr) {
        // SAFETY: fixed filename under the private directory we opened and locked.
        // An empty marker carries no media or network data; never follow links.
        let result = unsafe {
            libc::openat(
                self.dir.0,
                name.as_ptr(),
                libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                0o600,
            )
        };
        let _owned = Fd::new(result);
    }
}

impl Drop for Ingress {
    fn drop(&mut self) {
        // SAFETY: the lease is still held; only this instance can replace NAME.
        unsafe { libc::unlinkat(self.dir.0, NAME.as_ptr(), 0) };
    }
}

fn datagram(domain: c_int) -> Option<Fd> {
    // SAFETY: creates a datagram descriptor, without binding a network address.
    Fd::new(unsafe {
        libc::socket(
            domain,
            libc::SOCK_DGRAM | libc::SOCK_NONBLOCK | libc::SOCK_CLOEXEC,
            0,
        )
    })
}

fn destination(ip: [u8; 4], port: u16) -> Option<Fd> {
    let socket = datagram(libc::AF_INET)?;
    let address = libc::sockaddr_in {
        sin_family: libc::AF_INET as libc::sa_family_t,
        sin_port: port.to_be(),
        sin_addr: libc::in_addr {
            s_addr: u32::from_ne_bytes(ip),
        },
        sin_zero: [0; 8],
    };
    // SAFETY: datagram connect selects a destination; it is not a listener.
    (unsafe {
        libc::connect(
            socket.0,
            (&raw const address).cast(),
            size_of_val(&address) as _,
        )
    } == 0)
        .then_some(socket)
}

fn stat(fd: &Fd) -> Option<libc::stat> {
    let mut result = MaybeUninit::uninit();
    // SAFETY: fstat initializes result when successful.
    if unsafe { libc::fstat(fd.0, result.as_mut_ptr()) } == 0 {
        // SAFETY: successful fstat.
        Some(unsafe { result.assume_init() })
    } else {
        None
    }
}

fn monotonic_ns() -> Option<u64> {
    let mut time = MaybeUninit::<libc::timespec>::uninit();
    // SAFETY: successful clock_gettime initializes a valid timespec.
    if unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, time.as_mut_ptr()) } != 0 {
        return None;
    }
    // SAFETY: initialized by clock_gettime.
    let time = unsafe { time.assume_init() };
    Some(
        u64::try_from(time.tv_sec)
            .ok()?
            .saturating_mul(1_000_000_000)
            + u64::try_from(time.tv_nsec).ok()?,
    )
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct Generation(libc::dev_t, libc::ino_t, libc::time_t, libc::c_long);

fn generation(info: &libc::stat) -> Generation {
    Generation(info.st_dev, info.st_ino, info.st_ctime, info.st_ctime_nsec)
}

fn wifi_source() -> Option<Generation> {
    // SAFETY: fixed mcud path; do not follow links or wait on special files.
    let fd = Fd::new(unsafe {
        libc::open(
            SOURCE.as_ptr(),
            libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC,
        )
    })?;
    let info = stat(&fd)?;
    // SAFETY: geteuid reads process metadata only.
    if info.st_uid != unsafe { libc::geteuid() }
        || info.st_mode & libc::S_IFMT != libc::S_IFREG
        || info.st_mode & 0o777 != 0o600
    {
        return None;
    }
    let mut source = [0_u8; 2];
    // SAFETY: valid read buffer, with room to detect trailing bytes.
    let size = unsafe { libc::read(fd.0, source.as_mut_ptr().cast(), source.len()) };
    if size != 1 || source[0] != b'W' {
        return None;
    }
    // SAFETY: the live fd is ours. Only a conflicting exclusive lease counts
    // as active; an acquired lock or any other failure rejects a stale record.
    let held = unsafe {
        libc::flock(fd.0, libc::LOCK_SH | libc::LOCK_NB) != 0
            && *libc::__errno_location() == libc::EWOULDBLOCK
    };
    held.then(|| generation(&info))
}

fn wait_ms(pending: i32) -> i32 {
    // Close the signal-before-poll race without polling at the audio cadence.
    if pending < 0 { 500 } else { pending }
}

#[cfg(feature = "album-palette")]
fn palette_key() -> Option<Generation> {
    let mut info = MaybeUninit::uninit();
    // SAFETY: fixed pathname, fstatat initializes info only on success.
    if unsafe {
        libc::fstatat(
            libc::AT_FDCWD,
            c"/etc/mcud-palette.key".as_ptr(),
            info.as_mut_ptr(),
            libc::AT_SYMLINK_NOFOLLOW,
        )
    } != 0
    {
        return None;
    }
    // SAFETY: fstatat above succeeded; the relay never reads the key.
    let info = unsafe { info.assume_init() };
    (info.st_uid == 0
        && info.st_mode & libc::S_IFMT == libc::S_IFREG
        && info.st_mode & 0o777 == 0o600
        && info.st_size == 78)
        .then(|| generation(&info))
}

#[cfg(feature = "album-palette")]
const INGRESS_LEN: usize = crate::palette::LEN;
#[cfg(not(feature = "album-palette"))]
const INGRESS_LEN: usize = LEN;

fn send(udp: &Fd, frame: &[u8]) -> bool {
    // SAFETY: the live UDP peer is fixed; a full queue drops instead of waiting.
    (unsafe {
        libc::send(
            udp.0,
            frame.as_ptr().cast::<c_void>(),
            frame.len(),
            libc::MSG_DONTWAIT | libc::MSG_NOSIGNAL,
        )
    }) == frame.len() as isize
}

#[cfg(feature = "album-palette")]
fn track_generation(
    palette: &mut crate::palette::Palette,
    saved: &mut Option<Generation>,
    current: Option<Generation>,
) -> bool {
    if *saved != current || current.is_none() {
        palette.revoke();
        *saved = current;
    }
    current.is_some()
}

fn run(input: &Ingress, udp: &Fd, preview: bool) -> Option<()> {
    let mut audio_receipt = preview;
    #[cfg(feature = "album-palette")]
    let mut color_receipt = preview;
    let mut relay = Relay::default();
    #[cfg(feature = "album-palette")]
    let mut palette = crate::palette::Palette::default();
    #[cfg(feature = "album-palette")]
    let (mut source, mut key) = (None, None);
    let mut fd = libc::pollfd {
        fd: input.socket.0,
        events: libc::POLLIN,
        revents: 0,
    };
    while !STOP.load(Ordering::Relaxed) {
        // SAFETY: fd is initialized and points to one live descriptor.
        let r = unsafe { libc::poll(&mut fd, 1, wait_ms(relay.wait_ms(monotonic_ns()?))) };
        if STOP.load(Ordering::Relaxed) {
            break;
        }
        if r < 0 {
            // SAFETY: errno pointer belongs to this thread.
            if unsafe { *libc::__errno_location() } == libc::EINTR {
                continue;
            }
            return None;
        }
        if fd.revents & (libc::POLLHUP | libc::POLLERR | libc::POLLNVAL) != 0 {
            return None;
        }
        if fd.revents & libc::POLLIN != 0 {
            let now = monotonic_ns()?;
            for _ in 0..MAX_DRAIN {
                let mut packet = [0_u8; INGRESS_LEN];
                // SAFETY: MSG_TRUNC returns the datagram size, even if it exceeds packet.
                let got = unsafe {
                    libc::recv(
                        fd.fd,
                        packet.as_mut_ptr().cast(),
                        INGRESS_LEN,
                        libc::MSG_DONTWAIT | libc::MSG_TRUNC,
                    )
                };
                if got < 0 {
                    break;
                }
                if got == LEN as isize {
                    relay.accept(&packet[..LEN], now);
                }
                #[cfg(feature = "album-palette")]
                if got == crate::palette::LEN as isize
                    && track_generation(&mut palette, &mut source, wifi_source())
                    && track_generation(&mut palette, &mut key, palette_key())
                {
                    palette.accept(packet, now);
                }
            }
        }
        let now = monotonic_ns()?;
        relay.forward(now, |frame| {
            // Gate each eligible vector (<=50/s), never read from the PCM callback.
            let live = wifi_source();
            #[cfg(feature = "album-palette")]
            track_generation(&mut palette, &mut source, live);
            if live.is_none() {
                return false;
            }
            let sent = send(udp, frame);
            if sent && audio_receipt && frame[6..10].iter().any(|&v| v != 0) {
                audio_receipt = false;
                input.preview_receipt(c".preview-audio");
            }
            #[cfg(feature = "album-palette")]
            if sent {
                palette.audio_forwarded(now);
            }
            sent
        });
        #[cfg(feature = "album-palette")]
        if palette.has_pending()
            && track_generation(&mut palette, &mut source, wifi_source())
            && track_generation(&mut palette, &mut key, palette_key())
        {
            palette.forward(now, |frame| {
                let sent = send(udp, frame);
                if sent && color_receipt && frame[6] == 3 {
                    color_receipt = false;
                    input.preview_receipt(c".preview-color");
                }
                sent
            });
        }
    }
    Some(())
}

fn note(msg: &[u8]) {
    // SAFETY: stderr sees only static diagnostics.
    unsafe { libc::write(libc::STDERR_FILENO, msg.as_ptr().cast(), msg.len()) };
}

fn fail(msg: &[u8]) -> c_int {
    note(msg);
    1
}

#[unsafe(no_mangle)]
unsafe extern "C" fn main(argc: c_int, argv: *const *const c_char) -> c_int {
    if !(2..=4).contains(&argc) {
        return fail(b"Usage: c3-dbat-relay LOCAL_IPV4 [PORT [--preview-receipt]]\n");
    }
    let preview = if argc == 4 {
        // SAFETY: bounded argc and a literal option; no user-controlled file path.
        if unsafe { CStr::from_ptr(*argv.add(3)) } != c"--preview-receipt" {
            return fail(b"c3-dbat-relay: unsupported preview option\n");
        }
        true
    } else {
        false
    };
    // SAFETY: libc passes a C argv array of argc entries.
    let ip = unsafe { CStr::from_ptr(*argv.add(1)) };
    let Some(ip) = local_ipv4(ip.to_bytes()) else {
        return fail(b"c3-dbat-relay: expected a numeric local IPv4 address\n");
    };
    let port = if argc >= 3 {
        // SAFETY: a third argument is present.
        let port_arg = unsafe { CStr::from_ptr(*argv.add(2)) };
        let Some(port) = port(port_arg.to_bytes()) else {
            return fail(b"c3-dbat-relay: invalid port\n");
        };
        port
    } else {
        DEFAULT_PORT
    };
    // SAFETY: sigaction is initialized with an empty mask and a signal-safe handler.
    unsafe {
        let mut action: libc::sigaction = core::mem::zeroed();
        action.sa_sigaction = stop as *const () as libc::sighandler_t;
        libc::sigemptyset(&mut action.sa_mask);
        if libc::sigaction(libc::SIGINT, &action, ptr::null_mut()) != 0
            || libc::sigaction(libc::SIGTERM, &action, ptr::null_mut()) != 0
        {
            return fail(b"c3-dbat-relay: signal setup failed\n");
        }
    }
    let Some(input) = Ingress::open() else {
        return fail(b"c3-dbat-relay: cannot reserve private ingress\n");
    };
    let Some(udp) = destination(ip, port) else {
        return fail(b"c3-dbat-relay: UDP destination unavailable\n");
    };
    if wifi_source().is_none() {
        note(b"c3-dbat-relay: no confirmed Wi-Fi from Rust mcud; output gated\n");
    }
    if run(&input, &udp, preview).is_some() {
        0
    } else {
        fail(b"c3-dbat-relay: input loop failed\n")
    }
}
