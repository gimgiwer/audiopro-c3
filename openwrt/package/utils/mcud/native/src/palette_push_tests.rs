use super::*;
use crate::palette::{FileStamp, Proof};
use hmac::Mac;

const CLIENT: Nonce = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15];
const SERVER: Nonce = [
    16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31,
];
const MAC: &str = "02:00:00:00:00:42";
const ACTIVE: Packet = *b"DBPL\x01\x00\x03\x0a\x04\x06\x78\x7a\x84\x32\x40\x0c";
const CLEAR0: &str = "000000000001000000000000000000f3bb25651735f55c742f8075e9e2b80c0597655993fa47af2927f81a56f29e93";
const ACTIVE1: &str = "0000000100030a0406787a8432400c4d1e8a35b21ba27ded85987d683bdfa022eef839db656eb6fa0309081427ae8d";
const LEASE2: &str = "0000000201030a0406787a8432400ce3d3700294508a64b1631237fdd99f7866d7abbcd2d2a9916faa44d4b12f4a6f";
const HELLO: &str = "h000102030405060708090a0b0c0d0e0f0d70db8027be1b27d04d71d3c1bc90a12369fddce50fdb51d85275aec3b5c124";
const CHALLENGE: &str = "s101112131415161718191a1b1c1d1e1f0b1b904465d2a08ebf3a02c05d01bf3223813826fc472e508a4e19427b91cabf";
const SUBSCRIBE: &str = "a77d255cccca73cb962745de22a74b4a2c687e2e52b899b13eb285dcd2094be0f";
const ACK: &str = "k78e44f4d7a1745dfabe95809ffa724b4fd5cdad9c1940812d36b6ea595b8331e";

fn client() -> PushClient {
    PushClient::new(Key {
        binding: None,
        player: [2, 0, 0, 0, 0, 0x42],
        secret: std::array::from_fn(|i| i as u8),
    })
}

fn reply(c: &mut PushClient, now: Instant, from: &str, data: &str) -> Option<Line> {
    c.receive(now, format!("c3pal2 {from} {data}").as_bytes())
}

fn event(c: &mut PushClient, time: Instant, raw: &str) {
    assert!(
        c.receive(time, format!("c3pstate2 e{raw}").as_bytes())
            .is_none()
    );
}

fn send(c: &mut PushClient, t: Instant, seq: u32, kind: u8, packet: Packet) {
    let mut body = [0; BODY];
    body[..4].copy_from_slice(&seq.to_be_bytes());
    body[4] = kind;
    body[5..].copy_from_slice(&packet[6..]);
    let mac: Proof = c
        .key
        .mac_in(DOMAIN, b"event", &CLIENT, &SERVER)
        .chain_update(body)
        .finalize()
        .into_bytes()
        .into();
    let raw = body
        .into_iter()
        .chain(mac)
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    event(c, t, &raw);
}

fn ready(c: &mut PushClient, now: Instant) {
    let first = c.tick_with(now, Some(MAC), true, || Some(CLIENT)).unwrap();
    assert_eq!(first.bytes(), format!("c3pal2 {HELLO} ?\n").as_bytes());
    assert!(reply(c, now, "hwrong", CHALLENGE).is_none());
    let proof = reply(c, now, HELLO, CHALLENGE).unwrap();
    assert_eq!(proof.bytes(), format!("c3pal2 {SUBSCRIBE} ?\n").as_bytes());
    assert!(reply(c, now, SUBSCRIBE, ACK).is_none());
    c.playback(true);
    event(c, now, CLEAR0);
    assert!(c.take().is_none());
}

#[test]
fn golden_stream_defers_duplicates_and_only_active_lease_renews() {
    let mut c = client();
    let start = Instant::now();
    ready(&mut c, start);
    event(&mut c, start, ACTIVE1);
    assert_eq!(c.take(), Some(ACTIVE));
    event(&mut c, start, ACTIVE1);
    assert!(c.take().is_none());
    for seconds in 1..=4 {
        assert!(
            c.tick_with(
                start + Duration::from_secs(seconds),
                Some(MAC),
                true,
                || panic!("idle tick attempted handshake")
            )
            .is_none()
        );
    }
    let at = start + Duration::from_secs(5);
    event(&mut c, at, LEASE2);
    assert_eq!(c.take(), Some(ACTIVE));
    let now = start + Duration::from_secs(9);
    assert!(c.tick(now, Some(MAC), true).is_none());
    assert!(c.take().is_none());
    let expired = at + ACTIVE_TTL;
    send(&mut c, expired, 3, 1, ACTIVE);
    assert_eq!(c.take(), Some(CLEAR));
    assert!(c.tick(expired, Some(MAC), true).is_none());
    assert!(c.take().is_none());
    // After expiry, the cached frame is not enough; a genuine fresh full can render.
    send(&mut c, expired, 4, 0, ACTIVE);
    assert_eq!(c.take(), Some(ACTIVE));
}

#[test]
fn source_and_playback_revoke_never_let_cached_lease_relight() {
    let mut c = client();
    let now = Instant::now();
    ready(&mut c, now);
    event(&mut c, now, ACTIVE1);
    assert_eq!(c.take(), Some(ACTIVE));
    c.suspend_source();
    assert_eq!(c.take(), Some(CLEAR));
    event(&mut c, now, LEASE2);
    assert!(c.take().is_none());
    assert!(c.tick(now, Some(MAC), true).is_none());
    send(&mut c, now, 3, 1, ACTIVE);
    assert!(c.take().is_none());
    send(&mut c, now, 4, 0, ACTIVE);
    assert_eq!(c.take(), Some(ACTIVE));
    c.playback(false);
    assert_eq!(c.take(), Some(CLEAR));
    send(&mut c, now, 5, 0, ACTIVE);
    assert!(c.take().is_none());
    c.playback(true);
    send(&mut c, now, 6, 1, ACTIVE);
    assert!(c.take().is_none());
    send(&mut c, now, 7, 0, ACTIVE);
    assert_eq!(c.take(), Some(ACTIVE));
    c.disconnected();
    assert_eq!(c.take(), Some(CLEAR));
    // Fresh TCP is Idle. Old authenticated bytes cannot relight it.
    send(&mut c, now, 8, 0, ACTIVE);
    assert!(c.take().is_none());
}

#[test]
fn wrong_mac_cannot_clear_or_renew_but_signed_gap_fails_closed() {
    let mut c = client();
    let now = Instant::now();
    ready(&mut c, now);
    event(&mut c, now, ACTIVE1);
    assert_eq!(c.take(), Some(ACTIVE));
    let mut tampered = LEASE2.to_owned();
    tampered.replace_range(93..94, "0");
    event(&mut c, now, &tampered);
    assert!(c.take().is_none());
    assert!(matches!(c.state, State::Live { next: 2, .. }));
    send(&mut c, now, 3, 0, ACTIVE);
    assert_eq!(c.take(), Some(CLEAR));
    assert!(matches!(c.state, State::Disabled));
    assert!(c.tick(now, Some(MAC), true).is_none());
}

#[test]
fn revoked_local_key_and_terminal_clear_are_independent() {
    let mut c = client();
    let now = Instant::now();
    ready(&mut c, now);
    event(&mut c, now, ACTIVE1);
    assert_eq!(c.take(), Some(ACTIVE));
    send(&mut c, now, 2, 0, CLEAR);
    assert_eq!(c.take(), Some(CLEAR));
    send(&mut c, now, 3, 0, ACTIVE);
    assert_eq!(c.take(), Some(ACTIVE));
    c.key.binding = Some(("/__c3_pal2_missing".into(), FileStamp(0, 0, 0, 0)));
    send(&mut c, now, 4, 1, ACTIVE);
    assert_eq!(c.take(), Some(CLEAR));
    assert!(matches!(c.state, State::Disabled));
}

#[test]
fn denied_malformed_or_timed_out_handshake_never_falls_back() {
    let mut c = client();
    let now = Instant::now();
    assert!(
        c.tick_with(now, Some("02:00:00:00:00:23"), true, || panic!("wrong id"))
            .is_none()
    );
    assert!(
        c.tick_with(now, Some(MAC), false, || panic!("busy"))
            .is_none()
    );
    c.tick_with(now, Some(MAC), true, || Some(CLIENT)).unwrap();
    assert!(reply(&mut c, now, HELLO, "x").is_none());
    assert!(matches!(c.state, State::Disabled));
    assert!(
        c.tick_with(now + Duration::from_secs(12), Some(MAC), true, || panic!(
            "fallback"
        ))
        .is_none()
    );
    c.disconnected();
    c.tick_with(now, Some(MAC), true, || Some(CLIENT)).unwrap();
    assert!(reply(&mut c, now + TTL, HELLO, CHALLENGE).is_none());
    assert!(matches!(c.state, State::Disabled));
}

#[test]
fn a_wrapping_sequence_does_not_refresh() {
    let mut c = client();
    let now = Instant::now();
    ready(&mut c, now);
    c.state = State::Live {
        client: CLIENT,
        server: SERVER,
        next: u64::from(u32::MAX),
    };
    send(&mut c, now, u32::MAX, 0, ACTIVE);
    assert_eq!(c.take(), Some(ACTIVE));
    send(&mut c, now, 0, 1, ACTIVE);
    assert!(c.take().is_none());
    c.tick(now + ACTIVE_TTL, Some(MAC), true);
    assert_eq!(c.take(), Some(CLEAR));
}
