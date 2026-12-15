//! c3pal2: one authenticated subscription; no timed artwork requests.

use super::{CLEAR, Key, Line, N, Nonce, Packet, TAG, TTL, decode, nonce};
use hmac::Mac;
use std::time::{Duration, Instant};

const DOMAIN: &[u8] = b"c3-palette-lms/v2\0";
const LINE_PREFIX: &[u8; 7] = b"c3pal2 ";
const EVENT_PREFIX: &[u8] = b"c3pstate2 e";
const ACTIVE_TTL: Duration = Duration::from_secs(6);
const BODY: usize = 15;

#[derive(Clone, Copy)]
enum State {
    Idle,
    Hello {
        request: Line,
        client: Nonce,
        deadline: Instant,
    },
    Proof {
        request: Line,
        client: Nonce,
        server: Nonce,
        deadline: Instant,
    },
    Live {
        client: Nonce,
        server: Nonce,
        next: u64,
    },
    /// A cosmetic failure never disconnects the other features on this socket.
    Disabled,
}

pub(crate) struct PushClient {
    key: Key,
    state: State,
    source: bool,
    playing: bool,
    active: Option<(Packet, Instant)>,
    output: Option<Packet>,
}

impl PushClient {
    pub(crate) fn new(key: Key) -> Self {
        Self {
            key,
            state: State::Idle,
            source: false,
            playing: false,
            active: None,
            output: None,
        }
    }

    pub(crate) fn is_message(line: &[u8]) -> bool {
        line.starts_with(LINE_PREFIX) || line.starts_with(b"c3pstate2 ")
    }

    pub(crate) fn subscribed(&self) -> bool {
        matches!(self.state, State::Live { .. })
    }

    pub(crate) fn take(&mut self) -> Option<Packet> {
        self.output.take()
    }

    fn clear(&mut self) {
        if self.active.take().is_some() {
            self.output = Some(CLEAR);
        }
    }

    pub(crate) fn suspend_source(&mut self) {
        self.source = false;
        self.clear();
    }

    pub(crate) fn playback(&mut self, playing: bool) {
        self.playing = playing;
        if !playing {
            self.clear();
        }
    }

    pub(crate) fn disconnected(&mut self) {
        self.suspend_source();
        self.playing = false;
        self.state = State::Idle;
    }

    pub(crate) fn failed_send(&mut self) {
        self.state = State::Disabled;
        self.clear();
    }

    fn expire(&mut self, now: Instant) {
        if self.active.is_some_and(|(_, until)| now >= until) {
            self.clear();
        }
        match self.state {
            State::Hello { deadline, .. } | State::Proof { deadline, .. } if now >= deadline => {
                self.failed_send();
            }
            _ => {}
        }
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
        self.expire(now);
        if !player.is_some_and(|p| self.key.matches(p)) {
            self.suspend_source();
            return None;
        }
        self.source = true;
        if !available || !matches!(self.state, State::Idle) {
            return None;
        }
        if !self.key.provisioned() {
            self.failed_send();
            return None;
        }
        let client = entropy().filter(|n| *n != [0; N])?;
        let tag = self
            .key
            .mac_in(DOMAIN, b"hello", &client, b"")
            .finalize()
            .into_bytes();
        let request = Line::with_prefix(LINE_PREFIX, b'h', &client, &tag.into());
        self.state = State::Hello {
            request,
            client,
            deadline: now + TTL,
        };
        Some(request)
    }

    pub(crate) fn receive(&mut self, now: Instant, raw: &[u8]) -> Option<Line> {
        self.expire(now);
        let line = raw.strip_suffix(b"\r").unwrap_or(raw);
        if let Some(encoded) = line.strip_prefix(EVENT_PREFIX) {
            self.event(now, encoded);
            return None;
        }
        let line = line.strip_prefix(LINE_PREFIX)?;
        let separator = line.iter().position(|&b| b == b' ')?;
        let (original, response) = (&line[..separator], &line[separator + 1..]);
        match self.state {
            State::Hello {
                request,
                client,
                deadline,
            } if request.token() == original => {
                self.state = State::Disabled;
                if !self.key.provisioned() {
                    return None;
                }
                let challenge = decode::<{ N + TAG }>(response.strip_prefix(b"s")?)?;
                let server: Nonce = challenge[..N].try_into().ok()?;
                if server == [0; N]
                    || self
                        .key
                        .mac_in(DOMAIN, b"challenge", &client, &server)
                        .verify_slice(&challenge[N..])
                        .is_err()
                {
                    return None;
                }
                let tag = self
                    .key
                    .mac_in(DOMAIN, b"subscribe", &client, &server)
                    .finalize()
                    .into_bytes();
                let request = Line::with_prefix(LINE_PREFIX, b'a', b"", &tag.into());
                self.state = State::Proof {
                    request,
                    client,
                    server,
                    deadline,
                };
                Some(request)
            }
            State::Proof {
                request,
                client,
                server,
                ..
            } if request.token() == original => {
                self.state = State::Disabled;
                if !self.key.provisioned() {
                    return None;
                }
                let tag = decode::<TAG>(response.strip_prefix(b"k")?)?;
                if self
                    .key
                    .mac_in(DOMAIN, b"ack", &client, &server)
                    .verify_slice(&tag)
                    .is_ok()
                {
                    self.state = State::Live {
                        client,
                        server,
                        next: 0,
                    };
                }
                None
            }
            _ => None,
        }
    }

    fn event(&mut self, now: Instant, encoded: &[u8]) {
        let State::Live {
            client,
            server,
            next,
        } = self.state
        else {
            return;
        };
        if !self.key.provisioned() {
            self.failed_send();
            return;
        }
        let Some(frame) = decode::<{ BODY + TAG }>(encoded) else {
            return;
        };
        let sequence = u64::from(u32::from_be_bytes(
            frame[..4].try_into().expect("fixed sequence"),
        ));
        if sequence < next
            || self
                .key
                .mac_in(DOMAIN, b"event", &client, &server)
                .chain_update(&frame[..BODY])
                .verify_slice(&frame[BODY..])
                .is_err()
        {
            return;
        }
        // TCP is ordered. An authenticated gap is a lost session, not a resync.
        if sequence != next {
            self.failed_send();
            return;
        }
        self.state = State::Live {
            client,
            server,
            next: next + 1,
        };
        let mut packet = CLEAR;
        packet[6..].copy_from_slice(&frame[5..BODY]);
        match (frame[4], packet[6]) {
            (0, 1) if packet == CLEAR => self.clear(),
            (0, 3) if self.source && self.playing => {
                self.active = Some((packet, now + ACTIVE_TTL));
                self.output = Some(packet);
            }
            (0, 3) => (),
            (1, 3) => {
                if self.source
                    && self.playing
                    && self
                        .active
                        .is_some_and(|(cached, until)| cached == packet && now < until)
                {
                    self.active = Some((packet, now + ACTIVE_TTL));
                    // Same RGB, just refresh the unchanged sphere receiver's own TTL.
                    self.output = Some(packet);
                }
            }
            _ => self.failed_send(),
        }
    }
}

#[cfg(test)]
#[path = "palette_push_tests.rs"]
mod tests;
