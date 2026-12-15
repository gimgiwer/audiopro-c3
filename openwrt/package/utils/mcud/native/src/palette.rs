//! Optional palette protocols over the existing LMS TCP connection.

#[path = "palette_push.rs"]
mod push;
pub(crate) use push::PushClient;

use hmac::{Hmac, Mac};
use sha2::Sha256;
use std::fs::{Metadata, OpenOptions};
use std::io::{self, Read};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};
use zeroize::Zeroize;

const DOMAIN: &[u8] = b"c3-palette-lms/v1\0";
const LINE_PREFIX: &[u8] = b"c3pal1 ";
const TTL: Duration = Duration::from_secs(2);
const ACTIVE_TTL: Duration = Duration::from_secs(3);
const INTERVAL: Duration = Duration::from_secs(1);
const N: usize = 16;
const TAG: usize = 32;
const MAX_TOKEN: usize = 1 + (N + TAG) * 2;
const MSG: usize = LINE_PREFIX.len() + MAX_TOKEN + 3;
const HEX: &[u8; 16] = b"0123456789abcdef";

type Nonce = [u8; N];
type Proof = [u8; TAG];
pub(crate) type Packet = [u8; 16];

pub(crate) const CLEAR: Packet = *b"DBPL\x01\x00\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00";

#[derive(Clone, Copy, PartialEq, Eq)]
struct FileStamp(u64, u64, i64, i64);

impl FileStamp {
    fn private(metadata: &Metadata) -> Option<Self> {
        (metadata.is_file()
            && metadata.uid() == 0
            && metadata.mode() & 0o777 == 0o600
            && metadata.len() == 78)
            .then(|| {
                Self(
                    metadata.dev(),
                    metadata.ino(),
                    metadata.ctime(),
                    metadata.ctime_nsec(),
                )
            })
    }
}

pub(crate) struct Key {
    binding: Option<(PathBuf, FileStamp)>,
    player: [u8; 6],
    secret: [u8; 32],
}

impl Key {
    pub(crate) fn load(path: &Path) -> io::Result<Self> {
        let mut file = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW)
            .open(path)?;
        let metadata = file.metadata()?;
        let stamp =
            FileStamp::private(&metadata).ok_or(io::Error::other("invalid palette key file"))?;
        let mut bytes = [0; 79];
        let result = (|| {
            file.read_exact(&mut bytes[..78])?;
            if file.read(&mut bytes[78..])? != 0 || bytes[12] != b' ' || bytes[77] != b'\n' {
                return Err(io::Error::other("invalid palette key format"));
            }
            let player = decode(&bytes[..12]).ok_or(io::Error::other("invalid palette player"))?;
            let mut secret: [u8; 32] =
                decode(&bytes[13..77]).ok_or(io::Error::other("invalid palette key format"))?;
            if player == [0; 6] || player[0] & 1 != 0 || secret == [0; 32] {
                secret.zeroize();
                return Err(io::Error::other("invalid palette key or player"));
            }
            let key = Self {
                binding: Some((path.to_owned(), stamp)),
                player,
                secret,
            };
            secret.zeroize();
            Ok(key)
        })();
        bytes.zeroize();
        result
    }

    fn provisioned(&self) -> bool {
        if let Some((path, stamp)) = &self.binding {
            std::fs::symlink_metadata(path)
                .ok()
                .and_then(|m| FileStamp::private(&m))
                == Some(*stamp)
        } else {
            // Fixed keys without a private-file stamp exist only in unit tests.
            cfg!(test)
        }
    }

    fn matches(&self, player: &str) -> bool {
        let bytes = player.as_bytes();
        bytes.len() == 17
            && self.player.iter().enumerate().all(|(i, &id)| {
                let hi = bytes[i * 3].to_ascii_lowercase();
                let lo = bytes[i * 3 + 1].to_ascii_lowercase();
                hi == HEX[usize::from(id >> 4)]
                    && lo == HEX[usize::from(id & 15)]
                    && (i == 5 || bytes[i * 3 + 2] == b':')
            })
    }

    fn mac(&self, phase: &[u8], client: &Nonce, extra: &[u8]) -> Hmac<Sha256> {
        self.mac_in(DOMAIN, phase, client, extra)
    }

    fn mac_in(&self, domain: &[u8], phase: &[u8], client: &Nonce, extra: &[u8]) -> Hmac<Sha256> {
        // SHA-256 HMAC supports every key size; ours is always exactly 32 B.
        let mut mac = Hmac::<Sha256>::new_from_slice(&self.secret).expect("fixed HMAC key size");
        mac.update(domain);
        mac.update(phase);
        mac.update(b"\0");
        mac.update(&self.player);
        mac.update(client);
        mac.update(extra);
        mac
    }
}

impl Drop for Key {
    fn drop(&mut self) {
        self.secret.zeroize();
    }
}

#[derive(Clone, Copy)]
pub(crate) struct Line {
    raw: [u8; MSG],
    end: usize,
}

impl Line {
    fn make(letter: u8, prefix: &[u8], tag: &Proof) -> Self {
        Self::with_prefix(b"c3pal1 ", letter, prefix, tag)
    }

    fn with_prefix(
        protocol: &[u8; LINE_PREFIX.len()],
        letter: u8,
        prefix: &[u8],
        tag: &Proof,
    ) -> Self {
        let mut raw = [0; MSG];
        raw[..LINE_PREFIX.len()].copy_from_slice(protocol);
        let start = LINE_PREFIX.len();
        raw[start] = letter;
        let mut end = start + 1;
        for &byte in prefix.iter().chain(tag) {
            raw[end] = HEX[usize::from(byte >> 4)];
            raw[end + 1] = HEX[usize::from(byte & 15)];
            end += 2;
        }
        raw[end..end + 3].copy_from_slice(b" ?\n");
        Self { raw, end: end + 3 }
    }

    pub(crate) fn bytes(&self) -> &[u8] {
        &self.raw[..self.end]
    }

    fn token(&self) -> &[u8] {
        &self.raw[LINE_PREFIX.len()..self.end - 3]
    }
}

#[derive(Clone, Copy)]
struct Exchange {
    request: Line,
    client: Nonce,
    server: Option<Nonce>,
    expires: Instant,
}

pub(crate) struct Client {
    key: Key,
    next_pull: Instant,
    pending: Option<Exchange>,
    active_until: Option<Instant>,
    output: Option<Packet>,
    allowed: bool,
}

impl Client {
    pub(crate) fn new(key: Key, now: Instant) -> Self {
        Self {
            key,
            next_pull: now,
            pending: None,
            active_until: None,
            output: None,
            allowed: false,
        }
    }

    pub(crate) fn revoke(&mut self) {
        self.allowed = false;
        self.pending = None;
        if self.active_until.take().is_some() {
            self.output = Some(CLEAR);
        }
    }

    pub(crate) fn take(&mut self) -> Option<Packet> {
        self.output.take()
    }

    pub(crate) fn failed_send(&mut self) {
        self.pending = None;
    }

    pub(crate) fn tick(
        &mut self,
        now: Instant,
        player: Option<&str>,
        available: bool,
    ) -> Option<Line> {
        self.tick_with(now, player, available, nonce)
    }

    fn tick_with(
        &mut self,
        now: Instant,
        player: Option<&str>,
        available: bool,
        entropy: impl FnOnce() -> Option<Nonce>,
    ) -> Option<Line> {
        if !player.is_some_and(|p| self.key.matches(p)) {
            self.revoke();
            return None;
        }
        self.allowed = true;
        if self.active_until.is_some_and(|end| now >= end) {
            self.active_until = None;
            self.output = Some(CLEAR);
        }
        if self.pending.is_some_and(|pending| now >= pending.expires) {
            self.pending = None;
        }
        if !available || now < self.next_pull || self.pending.is_some() {
            return None;
        }
        self.next_pull = now + INTERVAL;
        if !self.key.provisioned() {
            self.revoke();
            return None;
        }
        let client = entropy().filter(|nonce| *nonce != [0; N])?;
        let tag = self.key.mac(b"hello", &client, b"").finalize().into_bytes();
        let request = Line::make(b'h', &client, &tag.into());
        self.pending = Some(Exchange {
            request,
            client,
            server: None,
            expires: now + TTL,
        });
        Some(request)
    }

    pub(crate) fn is_reply(line: &[u8]) -> bool {
        line.starts_with(LINE_PREFIX)
    }

    pub(crate) fn receive(&mut self, now: Instant, line: &[u8]) -> Option<Line> {
        let pending = self.pending?;
        if !self.allowed || now >= pending.expires {
            self.pending = None;
            return None;
        }
        let line = line
            .strip_suffix(b"\r")
            .unwrap_or(line)
            .strip_prefix(LINE_PREFIX)?;
        let separator = line.iter().position(|&b| b == b' ')?;
        let (original, response) = (&line[..separator], &line[separator + 1..]);
        if original != pending.request.token() {
            return None;
        }
        // An answer to this exact request consumes it, even when malformed.
        self.pending = None;
        if !self.key.provisioned() {
            self.revoke();
            return None;
        }
        if let Some(server) = pending.server {
            let frame = decode::<{ 10 + TAG }>(response.strip_prefix(b"p")?)?;
            let color = &frame[..10];
            if (color[0] != 3 && color != &CLEAR[6..])
                || self
                    .key
                    .mac(b"palette", &pending.client, &server)
                    .chain_update(color)
                    .verify_slice(&frame[10..])
                    .is_err()
            {
                return None;
            }
            let mut packet = CLEAR;
            packet[6..].copy_from_slice(color);
            self.active_until = (color[0] == 3).then_some(now + ACTIVE_TTL);
            self.output = Some(packet);
            return None;
        }
        let challenge = decode::<{ N + TAG }>(response.strip_prefix(b"s")?)?;
        let server: Nonce = challenge[..N].try_into().ok()?;
        if server == [0; N]
            || self
                .key
                .mac(b"challenge", &pending.client, &server)
                .verify_slice(&challenge[N..])
                .is_err()
        {
            return None;
        }
        let tag = self
            .key
            .mac(b"fetch", &pending.client, &server)
            .finalize()
            .into_bytes();
        let request = Line::make(b'a', b"", &tag.into());
        self.pending = Some(Exchange {
            request,
            server: Some(server),
            ..pending
        });
        Some(request)
    }
}

fn decode<const LEN: usize>(encoded: &[u8]) -> Option<[u8; LEN]> {
    fn digit(b: u8) -> Option<u8> {
        match b {
            b'0'..=b'9' => Some(b - b'0'),
            b'a'..=b'f' => Some(b - b'a' + 10),
            _ => None,
        }
    }
    if encoded.len() != LEN * 2 {
        return None;
    }
    let mut out = [0; LEN];
    for (out, pair) in out.iter_mut().zip(encoded.as_chunks::<2>().0) {
        *out = digit(pair[0])? * 16 + digit(pair[1])?;
    }
    Some(out)
}

#[cfg(test)]
pub(crate) fn fixture(now: Instant) -> Client {
    Client::new(
        Key {
            binding: None,
            player: [2, 0, 0, 0, 0, 0x42],
            secret: [7; 32],
        },
        now,
    )
}

fn nonce() -> Option<Nonce> {
    let mut nonce = [0; N];
    // SAFETY: bounded stack output; nonblocking while kernel entropy is unavailable.
    let got = unsafe { libc::getrandom(nonce.as_mut_ptr().cast(), N, libc::GRND_NONBLOCK) };
    (got == N as isize).then_some(nonce)
}

#[cfg(test)]
#[path = "palette_tests.rs"]
mod tests;
