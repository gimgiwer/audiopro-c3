pub(crate) const LEN: usize = 16;
const MS: u64 = 1_000_000;
const MIN_INTERVAL: u64 = 1_000 * MS;
const RECENT_AUDIO: u64 = 500 * MS;
const MAX_PENDING: u64 = 250 * MS;
pub(crate) type Frame = [u8; LEN];

#[derive(Default)]
pub(crate) struct Palette {
    pending: Option<(Frame, u64)>,
    last_audio: Option<u64>,
    next: u64,
    seq: u8,
}

impl Palette {
    pub(crate) fn accept(&mut self, frame: Frame, now: u64) {
        if frame[..5] == *b"DBPL\x01" && (frame[6] == 3 || (frame[6] == 1 && frame[7..] == [0; 9]))
        {
            self.pending = Some((frame, now));
        }
    }

    pub(crate) fn audio_forwarded(&mut self, now: u64) {
        self.last_audio = Some(now);
    }

    pub(crate) fn revoke(&mut self) {
        self.last_audio = None;
        self.pending = None;
    }

    pub(crate) fn forward(&mut self, now: u64, send: impl FnOnce(&Frame) -> bool) {
        let Some((mut frame, received)) = self.pending else {
            return;
        };
        let age_limit = if frame[6] == 1 {
            MIN_INTERVAL
        } else {
            MAX_PENDING
        };
        if now.saturating_sub(received) > age_limit {
            self.pending = None;
            return;
        }
        if now < self.next
            || !self
                .last_audio
                .is_some_and(|last| now.saturating_sub(last) <= RECENT_AUDIO)
        {
            return;
        }
        self.pending = None;
        self.next = now.saturating_add(MIN_INTERVAL);
        frame[5] = self.seq;
        if send(&frame) {
            self.seq = self.seq.wrapping_add(1);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const ACTIVE: Frame = *b"DBPL\x01\xff\x03\x01\x02\x03\x04\x05\x06\x07\x08\x09";
    const CLEAR: Frame = *b"DBPL\x01\xff\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00";

    #[test]
    fn exact_palette_gated_on_audio_quota_and_freshness() {
        let mut p = Palette::default();
        p.accept(ACTIVE, 0);
        p.forward(0, |_| panic!("no fresh DBAT"));
        p.audio_forwarded(0);
        p.forward(0, |f| {
            assert_eq!(f[5], 0);
            true
        });
        let mut bad = ACTIVE;
        bad[6] = 0xff;
        p.accept(bad, 0);
        bad[6] = 1;
        p.accept(bad, 0);
        p.audio_forwarded(MIN_INTERVAL);
        p.forward(MIN_INTERVAL, |_| panic!("invalid flags/payload"));
        p.accept(ACTIVE, MIN_INTERVAL);
        p.forward(MIN_INTERVAL, |f| {
            assert_eq!(f[5], 1);
            true
        });
        p.accept(ACTIVE, MIN_INTERVAL);
        p.forward(MIN_INTERVAL + 1, |_| panic!("1 per second limit"));
        p.audio_forwarded(2 * MIN_INTERVAL);
        p.forward(2 * MIN_INTERVAL, |_| panic!("stale active must drop"));
    }

    #[test]
    fn clear_replaces_pending_revoke_drops_all_and_failure_does_not_consume_seq() {
        let mut p = Palette::default();
        p.audio_forwarded(0);
        p.accept(ACTIVE, 0);
        p.forward(0, |f| {
            assert_eq!(f[5], 0);
            false
        });
        p.accept(ACTIVE, MIN_INTERVAL / 2);
        p.accept(CLEAR, MIN_INTERVAL / 2);
        p.audio_forwarded(MIN_INTERVAL);
        p.forward(MIN_INTERVAL, |f| {
            let mut clear = CLEAR;
            clear[5] = 0;
            assert_eq!(*f, clear);
            true
        });
        p.accept(ACTIVE, 2 * MIN_INTERVAL);
        p.revoke();
        p.audio_forwarded(2 * MIN_INTERVAL);
        p.forward(2 * MIN_INTERVAL, |_| {
            panic!("revoke cleared old pending data")
        });
    }
}
