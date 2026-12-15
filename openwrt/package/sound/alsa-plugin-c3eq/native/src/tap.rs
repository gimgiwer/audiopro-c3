use core::mem::{offset_of, zeroed};
use core::ptr;

use crate::{Span, dbat::Detector};

const SOCKET_PATH: &[u8] = b"/tmp/c3-dbat/frames";

pub(crate) struct Tap {
    detector: Detector,
    fd: libc::c_int,
    peer: libc::sockaddr_un,
    peer_len: libc::socklen_t,
    seq: u8,
}

impl Tap {
    pub(crate) fn open(rate: u32) -> Option<Self> {
        Self::open_at(rate, SOCKET_PATH)
    }

    fn open_at(rate: u32, path: &[u8]) -> Option<Self> {
        let detector = Detector::new(rate)?;
        // SAFETY: all fields of sockaddr_un accept the zero bit pattern.
        let mut peer: libc::sockaddr_un = unsafe { zeroed() };
        if path.is_empty() || path.len() >= peer.sun_path.len() || path.contains(&0) {
            return None;
        }
        peer.sun_family = libc::AF_UNIX as libc::sa_family_t;
        for (byte, field) in path.iter().zip(&mut peer.sun_path) {
            *field = *byte as libc::c_char;
        }
        let peer_len =
            (offset_of!(libc::sockaddr_un, sun_path) + path.len() + 1) as libc::socklen_t;
        // SAFETY: a local datagram socket owns no borrowed state or storage.
        let fd = unsafe {
            libc::socket(
                libc::AF_UNIX,
                libc::SOCK_DGRAM | libc::SOCK_NONBLOCK | libc::SOCK_CLOEXEC,
                0,
            )
        };
        if fd < 0 {
            return None;
        }
        Some(Self {
            detector,
            fd,
            peer,
            peer_len,
            seq: 0,
        })
    }

    /// # Safety
    /// ALSA owns two valid S32_LE spans for all the requested frames.
    pub(crate) unsafe fn observe(&mut self, left: Span, right: Span, frames: usize) {
        let mut l = left.addr;
        let mut r = right.addr;
        for _ in 0..frames {
            // SAFETY: the caller checked both spans; channel offsets need not be aligned.
            let (left_sample, right_sample) = unsafe {
                (
                    i32::from_le(ptr::read_unaligned(l.cast::<i32>())),
                    i32::from_le(ptr::read_unaligned(r.cast::<i32>())),
                )
            };
            self.detector.feed(left_sample, right_sample);
            l = l.wrapping_add(left.stride);
            r = r.wrapping_add(right.stride);
        }
        let Some(vector) = self.detector.take_latest() else {
            return;
        };
        let frame = vector.packet(self.seq);
        // SAFETY: fd and sockaddr are live, and frame is wholly present for this call.
        let sent = unsafe {
            libc::sendto(
                self.fd,
                frame.as_ptr().cast(),
                frame.len(),
                libc::MSG_DONTWAIT | libc::MSG_NOSIGNAL,
                ptr::from_ref(&self.peer).cast(),
                self.peer_len,
            )
        };
        // Saturated queue or missing relay drops this frame. Never wait or retry here.
        if sent == frame.len() as libc::ssize_t {
            self.seq = self.seq.wrapping_add(1);
        }
    }
}

impl Drop for Tap {
    fn drop(&mut self) {
        // SAFETY: Tap exclusively owns this socket.
        unsafe { libc::close(self.fd) };
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::{ffi::OsStrExt, net::UnixDatagram};
    use std::time::Duration;

    #[test]
    fn tap_sends_features_only_and_never_queues_failures_itself() {
        let socket = std::env::temp_dir().join(format!("c3-dbat-test-{}.sock", std::process::id()));
        let mut tap = Tap::open_at(48_000, socket.as_os_str().as_bytes()).unwrap();
        let tone = |i: usize| {
            if i % 480 < 240 {
                i32::MAX.to_le()
            } else {
                i32::MIN.to_le()
            }
        };
        let mut left: [i32; 2_400] = core::array::from_fn(tone);
        let mut right: [i32; 2_400] = core::array::from_fn(|i| tone(i + 240));
        let l = Span {
            addr: left.as_mut_ptr().cast(),
            stride: 4,
        };
        let r = Span {
            addr: right.as_mut_ptr().cast(),
            stride: 4,
        };
        // SAFETY: both arrays contain all the frames.
        unsafe { tap.observe(l, r, left.len()) };
        assert_eq!(tap.seq, 0, "missing relay must drop the vector");

        let receiver = UnixDatagram::bind(&socket).unwrap();
        receiver
            .set_read_timeout(Some(Duration::from_secs(1)))
            .unwrap();
        // SAFETY: both arrays contain all the frames.
        unsafe { tap.observe(l, r, left.len()) };
        let mut buf = [0; 128];
        assert_eq!(receiver.recv(&mut buf).unwrap(), 12);
        assert_eq!(&buf[..6], b"DBAT\x01\x02");
        assert_eq!(buf[10], 0);
        assert_eq!(buf[11], 0);
        assert_eq!(tap.seq, 1, "one latest vector per transfer");

        let small: libc::c_int = 1024;
        // SAFETY: fd is live and points to a c_int-sized socket option.
        assert_eq!(
            unsafe {
                libc::setsockopt(
                    tap.fd,
                    libc::SOL_SOCKET,
                    libc::SO_SNDBUF,
                    core::ptr::from_ref(&small).cast(),
                    core::mem::size_of_val(&small) as libc::socklen_t,
                )
            },
            0
        );
        for _ in 0..96 {
            // SAFETY: both arrays contain all the frames.
            unsafe { tap.observe(l, r, left.len()) };
        }
        assert!(
            (1..97).contains(&tap.seq),
            "expected saturation before 96 sends, seq={}",
            tap.seq
        );
        assert!(left.iter().enumerate().all(|(i, n)| *n == tone(i)));
        assert!(right.iter().enumerate().all(|(i, n)| *n == tone(i + 240)));
        drop(receiver);
        std::fs::remove_file(socket).unwrap();
    }
}
