use super::*;

const TARGET: &str = "02:00:00:00:00:42";
const C: Nonce = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15];
const S: Nonce = [
    16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31,
];
const HELLO: &[u8] = b"h000102030405060708090a0b0c0d0e0f633002902e976be15f230fdeb47cfef328599f1d4eea8985d1d9b1042c0a53a9";
const SERVER: &[u8] = b"s101112131415161718191a1b1c1d1e1ff74b304b03d3824e71ff6ad596e8b55cdadee908a1601d3c407a5ad3d99b147b";
const FETCH: &[u8] = b"a0073513b208ea19d88d5770ef9832b3473c9cee8375a564ff074253b35a74514";
const PALETTE: &[u8] =
    b"p030a0406787a8432400c205080aaf81bdc215d05f8e6210f2c70a4b5b0e9481866971460bf71db9e4417";

fn client(now: Instant) -> Client {
    Client::new(
        Key {
            binding: None,
            player: [2, 0, 0, 0, 0, 0x42],
            secret: core::array::from_fn(|i| i as u8),
        },
        now,
    )
}

fn echo(a: &[u8], b: &[u8]) -> Vec<u8> {
    [LINE_PREFIX, a, b" ", b].concat()
}

fn prompt(now: Instant) -> Client {
    let mut c = client(now);
    let request = c.tick_with(now, Some(TARGET), true, || Some(C)).unwrap();
    assert_eq!(request.bytes(), [LINE_PREFIX, HELLO, b" ?\n"].concat());
    c
}

fn challenge(c: &mut Client, now: Instant) {
    let request = c.receive(now, &echo(HELLO, SERVER)).unwrap();
    assert_eq!(request.bytes(), [LINE_PREFIX, FETCH, b" ?\n"].concat());
}

#[test]
fn ma_reference_vectors_and_single_use() {
    let now = Instant::now();
    let mut c = prompt(now);
    challenge(&mut c, now);
    assert!(c.receive(now, &echo(FETCH, PALETTE)).is_none());
    assert_eq!(
        c.take(),
        Some(*b"DBPL\x01\x00\x03\x0a\x04\x06\x78\x7a\x84\x32\x40\x0c")
    );
    assert!(c.receive(now, &echo(FETCH, PALETTE)).is_none());
    assert!(c.take().is_none());
    assert!(c.receive(now, &echo(HELLO, SERVER)).is_none());
    assert!(c.take().is_none());
    assert!(
        c.tick_with(now + Duration::from_millis(999), Some(TARGET), true, || {
            Some(S)
        })
        .is_none()
    );
    c.revoke();
    assert_eq!(c.take(), Some(CLEAR));
    assert!(c.take().is_none());
}

#[test]
fn unsigned_wrong_echo_and_late_data_are_not_fresh() {
    let now = Instant::now();
    let mut c = prompt(now);
    assert!(c.receive(now, &echo(b"hbad", SERVER)).is_none());
    challenge(&mut c, now);
    assert!(c.receive(now, &echo(FETCH, b"x")).is_none());
    assert!(c.receive(now, &echo(FETCH, PALETTE)).is_none());
    assert!(c.take().is_none());

    let mut late = prompt(now);
    challenge(&mut late, now);
    assert!(late.receive(now + TTL, &echo(FETCH, PALETTE)).is_none());
    assert!(late.take().is_none());
    let mut extra = prompt(now);
    assert!(
        extra
            .receive(now, &echo(HELLO, &[SERVER, b" extra"].concat()))
            .is_none()
    );
    assert!(extra.receive(now, &echo(HELLO, SERVER)).is_none());
}

#[test]
fn saturation_missing_player_entropy_and_expiry_fail_closed() {
    let now = Instant::now();
    let mut c = client(now);
    assert!(
        c.tick_with(now, None, true, || panic!("wrong player"))
            .is_none()
    );
    assert!(
        c.tick_with(now, Some(TARGET), false, || panic!("busy queue"))
            .is_none()
    );
    assert!(
        c.tick_with(now, Some(TARGET), true, || Some([0; 16]))
            .is_none()
    );
    assert!(
        c.tick_with(now + INTERVAL, Some(TARGET), true, || None)
            .is_none()
    );
    assert!(c.take().is_none());

    let mut active = prompt(now);
    challenge(&mut active, now);
    active.receive(now, &echo(FETCH, PALETTE));
    assert_eq!(active.take().unwrap()[6], 3);
    active.tick_with(now + ACTIVE_TTL, Some(TARGET), false, || {
        panic!("busy queue")
    });
    assert_eq!(active.take(), Some(CLEAR));
}

#[test]
fn rejected_mac_unauthorized_flags_and_wrong_track_key() {
    let now = Instant::now();
    let mut forged = prompt(now);
    challenge(&mut forged, now);
    let mut color = PALETTE.to_vec();
    color[5] = if color[5] == b'a' { b'b' } else { b'a' };
    forged.receive(now, &echo(FETCH, &color));
    assert!(forged.take().is_none());

    let mut flags = prompt(now);
    challenge(&mut flags, now);
    let payload = [0x05; 10];
    let mac = flags
        .key
        .mac(b"palette", &C, &S)
        .chain_update(payload)
        .finalize()
        .into_bytes();
    let invalid = Line::make(b'p', &payload, &mac.into());
    flags.receive(now, &echo(FETCH, invalid.token()));
    assert!(flags.take().is_none());

    let mut wrong = client(now);
    wrong.key.secret[4] ^= 0x11;
    let req = wrong
        .tick_with(now, Some(TARGET), true, || Some(C))
        .unwrap();
    assert!(wrong.receive(now, &echo(req.token(), SERVER)).is_none());
    assert!(wrong.take().is_none());
}
