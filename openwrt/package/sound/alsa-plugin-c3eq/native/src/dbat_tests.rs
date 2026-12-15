use super::*;

fn tone(detector: &mut Detector, rate: u32, hz: u32, count: u32, anti: bool) -> Bands {
    let mut latest = Bands::default();
    for frame in 0..count {
        let phase = f64::from(frame) * f64::from(hz) * std::f64::consts::TAU / f64::from(rate);
        let left = (phase.sin() * f64::from(i32::MAX / 2)) as i32;
        detector.feed(left, if anti { -left } else { left });
        if let Some(bands) = detector.take_latest() {
            latest = bands;
        }
    }
    latest
}

#[test]
fn emits_led_only_v1_layout() {
    let levels = Bands {
        bass: 34,
        mids: 123,
        highs: 234,
        kick: 220,
    };
    assert_eq!(
        levels.packet(255),
        [b'D', b'B', b'A', b'T', 1, 2, 34, 123, 234, 220, 0, 255]
    );
}

#[test]
fn supported_rates_and_exact_frame_cadence() {
    for rate in [44_100, 48_000] {
        let mut detector = Detector::new(rate).unwrap();
        let mut vectors = 0;
        for i in 0..rate {
            let x = if i % 16 < 8 {
                i32::MAX / 2
            } else {
                i32::MIN / 2
            };
            detector.feed(x, x);
            if detector.take_latest().is_some() {
                assert_eq!((i + 1) % (rate / 50), 0);
                vectors += 1;
            }
        }
        assert_eq!(vectors, 50);
    }
    assert!(Detector::new(0).is_none());
    assert!(Detector::new(96_000).is_none());
}

#[test]
fn bass_mid_high_tones_separate_at_both_rates() {
    for rate in [44_100, 48_000] {
        let bands = |hz| tone(&mut Detector::new(rate).unwrap(), rate, hz, rate, false);
        let bass = bands(55);
        let mids = bands(950);
        let highs = bands(10_800);
        assert!(
            u16::from(bass.bass) > 2 * u16::from(bass.mids) && bass.highs < bass.mids,
            "{bass:?}"
        );
        assert!(
            u16::from(mids.mids) > 2 * u16::from(mids.bass) && mids.mids > mids.highs,
            "{mids:?}"
        );
        assert!(
            u16::from(highs.highs) > 2 * u16::from(highs.mids) && highs.mids > highs.bass,
            "{highs:?}"
        );
    }
}

#[test]
fn antiphase_tone_does_not_cancel() {
    let rate = 48_000;
    let in_phase = tone(&mut Detector::new(rate).unwrap(), rate, 75, rate, false);
    let antiphase = tone(&mut Detector::new(rate).unwrap(), rate, 75, rate, true);
    assert!(in_phase.bass >= 200);
    assert!(antiphase.bass.abs_diff(in_phase.bass) <= 2);
    assert!(antiphase.mids.abs_diff(in_phase.mids) <= 2);
}

#[test]
fn idle_silence_suppresses_packets_and_ends_with_zero_vector() {
    let rate = 48_000;
    let mut detector = Detector::new(rate).unwrap();
    for _ in 0..rate {
        detector.feed(0, 0);
    }
    assert_eq!(detector.take_latest(), None);
    assert!(tone(&mut detector, rate, 60, rate, false).bass > 100);
    let mut zeroes = 0;
    for _ in 0..rate {
        detector.feed(0, 0);
        if detector.take_latest() == Some(Bands::default()) {
            zeroes += 1;
        }
    }
    assert_eq!(zeroes, 1);
    assert_eq!(detector.take_latest(), None);
    assert!(tone(&mut detector, rate, 60, rate / 10, false).bass > 100);
}

#[test]
fn latest_slot_replaces_backlog_and_kick_obeys_cooldown() {
    let rate = 48_000;
    let mut detector = Detector::new(rate).unwrap();
    let mut last_kick = None;
    for window in 0..20 {
        let gain = if matches!(window, 0 | 2 | 10 | 12 | 19) {
            0.9
        } else {
            0.08
        };
        for frame in 0..(rate / 50) {
            let phase = (f64::from(window) * f64::from(rate / 50) + f64::from(frame))
                * 55.0
                * std::f64::consts::TAU
                / f64::from(rate);
            let x = (phase.sin() * gain * f64::from(i32::MAX)) as i32;
            detector.feed(x, x);
        }
        if let Some(band) = detector.take_latest()
            && band.kick > 0
        {
            if let Some(last) = last_kick {
                assert!(window - last >= 5, "{last} -> {window}");
            }
            last_kick = Some(window);
        }
    }
    assert!(last_kick.is_some());
    for x in [i32::MIN, i32::MAX]
        .into_iter()
        .cycle()
        .take((rate / 2) as usize)
    {
        detector.feed(x, -x.saturating_add(1));
    }
    assert!(detector.take_latest().is_some());
    assert_eq!(detector.take_latest(), None);
    assert!(core::mem::size_of::<Detector>() < 128);
}
