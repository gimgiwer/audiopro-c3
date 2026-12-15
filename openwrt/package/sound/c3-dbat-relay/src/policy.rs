pub(crate) const LEN: usize = 12;
const NS_PER_MS: u64 = 1_000_000;
const INTERVAL_NS: u64 = 20 * NS_PER_MS;
const MAX_PENDING_NS: u64 = 100 * NS_PER_MS;
pub(crate) type Packet = [u8; LEN];

#[derive(Default)]
pub(crate) struct Relay {
    pending: Option<(Packet, u64)>,
    next: u64,
    seq: u8,
}

impl Relay {
    pub(crate) fn accept(&mut self, data: &[u8], now: u64) {
        let Ok(packet) = <Packet>::try_from(data) else {
            return;
        };
        if packet[..6] == *b"DBAT\x01\x02" && packet[10] == 0 {
            self.pending = Some((packet, now));
        }
    }

    pub(crate) fn wait_ms(&self, now: u64) -> i32 {
        if self.pending.is_some() {
            self.next
                .saturating_sub(now)
                .min(INTERVAL_NS)
                .div_ceil(NS_PER_MS) as i32
        } else {
            -1
        }
    }

    pub(crate) fn forward(&mut self, now: u64, send: impl FnOnce(&Packet) -> bool) {
        if now < self.next {
            return;
        }
        let Some((mut packet, received)) = self.pending.take() else {
            return;
        };
        if now.saturating_sub(received) > MAX_PENDING_NS {
            return;
        }
        self.next = now.saturating_add(INTERVAL_NS);
        packet[11] = self.seq;
        if send(&packet) {
            self.seq = self.seq.wrapping_add(1);
        }
    }
}

pub(crate) fn local_ipv4(raw: &[u8]) -> Option<[u8; 4]> {
    let mut ip = [0; 4];
    let mut words = raw.split(|&byte| byte == b'.');
    for field in &mut ip {
        let word = words.next()?;
        if word.is_empty() || word.len() > 3 || (word.len() > 1 && word[0] == b'0') {
            return None;
        }
        let number = decimal(word)?;
        *field = number.try_into().ok()?;
    }
    if words.next().is_some() || ip[3] == 255 {
        return None;
    }
    matches!(
        ip,
        [10 | 127, ..] | [172, 16..=31, ..] | [192, 168, ..] | [169, 254, ..]
    )
    .then_some(ip)
}

pub(crate) fn port(raw: &[u8]) -> Option<u16> {
    let value = decimal(raw)?;
    (value > 0).then_some(value)
}

fn decimal(raw: &[u8]) -> Option<u16> {
    if raw.is_empty() || !raw.iter().all(u8::is_ascii_digit) {
        return None;
    }
    raw.iter().try_fold(0_u16, |n, &digit| {
        n.checked_mul(10)?.checked_add(u16::from(digit - b'0'))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ms(value: u64) -> u64 {
        value * NS_PER_MS
    }

    fn frame(bass: u8, seq: u8) -> Packet {
        [b'D', b'B', b'A', b'T', 1, 2, bass, 44, 99, 130, 0, seq]
    }

    #[test]
    fn exact_led_vector_only() {
        let mut relay = Relay::default();
        for flags in 0..=u8::MAX {
            let mut raw = frame(77, 201);
            raw[5] = flags;
            relay.accept(&raw, 0);
            let mut sent = None;
            let now = ms(u64::from(flags) * 20);
            // Each sample uses the current window; only the LED-only case survives.
            relay.accept(&raw, now);
            relay.forward(now, |packet| {
                sent = Some(*packet);
                true
            });
            assert_eq!(sent, (flags == 2).then(|| frame(77, 0)));
        }
        let mut bad = frame(1, 2);
        bad[4] = 2;
        relay.accept(&bad, ms(6000));
        bad[4] = 1;
        bad[10] = 60;
        relay.accept(&bad, ms(6000));
        relay.accept(&frame(1, 1)[..11], ms(6000));
        let mut extra = [0; 13];
        extra[..LEN].copy_from_slice(&frame(1, 1));
        relay.accept(&extra, ms(6000));
        relay.forward(ms(6000), |_| panic!("invalid datagram forwarded"));
    }

    #[test]
    fn latest_only_rate_limit_and_success_sequence() {
        let mut relay = Relay::default();
        assert_eq!(relay.wait_ms(0), -1);
        relay.accept(&frame(10, 123), 0);
        relay.forward(0, |p| {
            assert_eq!(p, &frame(10, 0));
            true
        });
        relay.accept(&frame(11, 0), ms(1));
        relay.accept(&frame(12, 0), ms(9));
        assert_eq!(relay.wait_ms(ms(19)), 1);
        relay.forward(ms(19), |_| panic!("rate limit"));
        assert_eq!(relay.wait_ms(ms(20) - 1), 1);
        relay.forward(ms(20) - 1, |_| panic!("sub-millisecond early send"));
        relay.forward(ms(20), |p| {
            assert_eq!(p, &frame(12, 1));
            false
        });
        assert_eq!(relay.wait_ms(ms(21)), -1);
        relay.accept(&frame(13, 0), ms(22));
        relay.forward(ms(39), |_| panic!("failure cannot trigger immediate retry"));
        relay.forward(ms(40), |p| {
            assert_eq!(p, &frame(13, 1));
            true
        });
        relay.accept(&frame(14, 200), ms(42));
        relay.forward(ms(200), |_| panic!("stale vector replay"));
        assert_eq!(relay.wait_ms(ms(200)), -1);
    }

    #[test]
    fn wrapping_sequence_is_global() {
        let mut relay = Relay::default();
        for n in 0_u64..260 {
            relay.accept(&frame(207, 32), ms(n * 20));
            relay.forward(ms(n * 20), |p| {
                assert_eq!(p, &frame(207, n as u8));
                true
            });
        }
    }

    #[test]
    fn numeric_local_address_and_port_only() {
        for addr in [
            b"10.0.100.120".as_slice(),
            b"127.0.0.1",
            b"172.31.6.1",
            b"192.168.10.2",
            b"169.254.1.2",
        ] {
            assert!(local_ipv4(addr).is_some());
        }
        for addr in [
            b"0.0.0.0".as_slice(),
            b"8.8.8.8",
            b"239.0.1.2",
            b"10.0.0.255",
            b"10.0.0.1.1",
            b"10.0.0.01",
            b"10.0..1",
            b"10.0.-1.1",
            b"10.0.0.256",
            b"localhost",
        ] {
            assert_eq!(local_ipv4(addr), None, "{addr:?}");
        }
        assert_eq!(port(b"5569"), Some(5569));
        for raw in [b"0".as_slice(), b"65536", b"abc", b"-1"] {
            assert_eq!(port(raw), None);
        }
    }
}
