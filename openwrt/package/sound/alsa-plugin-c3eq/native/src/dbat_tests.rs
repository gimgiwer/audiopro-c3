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

fn frames(
    detector: &mut Detector,
    rate: u32,
    windows: usize,
    mut samples: impl FnMut(usize) -> (i32, i32),
) -> Vec<Bands> {
    let count = (rate / 50) as usize * windows;
    let mut out = Vec::new();
    for frame in 0..count {
        let (left, right) = samples(frame);
        detector.feed(left, right);
        if let Some(bands) = detector.take_latest() {
            out.push(bands);
        }
    }
    out
}

fn bass_sample(at: usize, rate: u32) -> i32 {
    ((at as f64 * 64.0 * std::f64::consts::TAU / f64::from(rate)).sin() * f64::from(i32::MAX / 3))
        as i32
}

#[test]
fn quarter_rate_treble_does_not_depend_on_sample_phase() {
    // At 48 kHz, the old stride sampled the same phase of a 12-kHz tone
    // forever. A mixed bass anchor exposes the difference without AGC
    // turning the only active band to full scale.
    for rate in [44_100, 48_000] {
        let amp = i32::MAX / 8;
        let quarter = [0, amp, 0, -amp];
        let avg = |phase| {
            let audio = frames(&mut Detector::new(rate).unwrap(), rate, 40, |frame| {
                let x = bass_sample(frame, rate) + quarter[(frame + phase) % 4];
                (x, -x)
            });
            audio[20..]
                .iter()
                .map(|band| u32::from(band.highs))
                .sum::<u32>()
                / (audio.len() - 20) as u32
        };
        let a = avg(0);
        let b = avg(1);
        assert!(a > 20 && b > 20 && a.abs_diff(b) <= 5, "{rate}: {a} vs {b}");
    }
}

#[test]
fn source_channels_can_be_swapped_or_inverted() {
    for rate in [44_100, 48_000] {
        let at = |mode: usize| {
            frames(&mut Detector::new(rate).unwrap(), rate, 25, |i| {
                let left = bass_sample(i, rate);
                let right = (i32::MAX / 8) * (if i % 16 < 8 { 1 } else { -1 });
                match mode {
                    0 => (left, right),
                    1 => (right, left),
                    2 => (-left, right),
                    _ => (0, left),
                }
            })
        };
        let normal = at(0);
        assert_eq!(normal, at(1));
        for (one, other) in normal.iter().zip(at(2)) {
            assert!(one.bass.abs_diff(other.bass) <= 2);
            assert!(one.mids.abs_diff(other.mids) <= 2);
            assert!(one.highs.abs_diff(other.highs) <= 2);
        }
        let one_channel = *at(3).last().unwrap();
        assert!(one_channel.bass > 120 && one_channel.bass > one_channel.mids);
    }
}

#[test]
fn rate_matched_cutoffs_keep_visual_balance() {
    for hz in [38, 64, 170, 950, 2_250, 10_800] {
        let calc = |rate| tone(&mut Detector::new(rate).unwrap(), rate, hz, rate, false);
        let a = calc(44_100);
        let b = calc(48_000);
        for diff in [
            a.bass.abs_diff(b.bass),
            a.mids.abs_diff(b.mids),
            a.highs.abs_diff(b.highs),
        ] {
            assert!(diff <= 12, "{hz} Hz: {a:?} vs {b:?}");
        }
    }
}

#[test]
fn attack_release_moves_toward_target_at_a_known_rate() {
    assert_eq!(follow(0, 200), 150);
    assert_eq!(follow(150, 200), 188);
    assert_eq!(follow(200, 40), 160);
    assert_eq!(follow(160, 40), 130);
    assert_eq!(follow(130, 40), 107);
    assert_eq!(follow(107, 40), 90);
    assert_eq!(follow(1, 0), 0);
    for rate in [44_100, 48_000] {
        let mut detector = Detector::new(rate).unwrap();
        let wide = frames(&mut detector, rate, 20, |at| {
            let gain = if at < (rate / 5) as usize { 1 } else { 6 };
            let x = bass_sample(at, rate) / gain;
            (x, x)
        });
        assert_eq!(wide.len(), 20);
        assert!(wide[1].bass >= 180);
        assert!(wide[10].bass > wide[11].bass);
        assert!(wide[11].bass > wide[14].bass);
        assert!(wide[14].bass > wide[19].bass);
        assert!(wide[19].bass > 20);
    }
}

#[test]
fn kicks_ignore_treble_and_respect_gap_through_silence() {
    for rate in [44_100, 48_000] {
        let mut detector = Detector::new(rate).unwrap();
        let mut kicks = Vec::new();
        for window in 0..18 {
            // Distinct bass onsets at 0, 4, 9. The one at 4 is still inside
            // the 5-window guard despite three completely quiet frames.
            let bands = frames(&mut detector, rate, 1, |i| {
                let x = match window {
                    0 | 4 | 9 => bass_sample(i, rate),
                    13 => [0, i32::MAX / 2, 0, i32::MIN / 2][i % 4],
                    _ => 0,
                };
                (x, -x)
            });
            if bands.first().is_some_and(|b| b.kick != 0) {
                kicks.push(window);
            }
        }
        assert_eq!(kicks, [0, 9], "{rate}");
    }
}

#[test]
fn constant_dc_does_not_hold_the_lights_on() {
    for rate in [44_100, 48_000] {
        let mut detector = Detector::new(rate).unwrap();
        let stats = frames(&mut detector, rate, 100, |_| (1 << 29, -(1 << 30)));
        assert!(stats.len() < 30, "{rate}: {} vectors", stats.len());
        assert_eq!(stats.last(), Some(&Bands::default()));
        assert!(frames(&mut detector, rate, 15, |_| (1 << 29, -(1 << 30))).is_empty());
    }
}
