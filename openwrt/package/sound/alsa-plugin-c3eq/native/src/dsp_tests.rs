use super::*;

const FIVE_BAND: &str = "\
preamp -3.5
peak 400 1.2 -1.5
lowshelf 120 0.7 3
highshelf 8000 0.7 6
highpass 34 .707
lowpass 16000 .707
";

// Captured from c3eq_init + c3eq_transfer in the C plugin.
#[test]
fn legacy_stereo_impulse_vectors_at_both_rates() {
    let mut eq = Eq::default();
    for (rate, expected) in [
        (
            44_100,
            [
                (590_914_520, 0),
                (454_382_160, 0),
                (-458_659_615, -295_457_263),
                (-12_563_142, -227_191_088),
                (184_781_463, 229_329_793),
                (-104_657_219, 6_281_547),
                (30_135_310, -92_390_764),
                (-14_510_147, 52_328_565),
                (-12_909_631, -15_067_714),
                (4_402_662, 7_254_999),
                (-9_358_482, 6_454_722),
                (-2_899_363, -2_201_445),
            ],
        ),
        (
            48_000,
            [
                (521_829_207, 0),
                (527_163_463, 0),
                (-358_277_556, -260_914_606),
                (-163_164_240, -263_581_737),
                (195_936_783, 179_138_767),
                (-35_282_093, 81_582_103),
                (-14_739_033, -97_968_419),
                (5_010_290, 17_641_008),
                (-14_450_656, 7_369_462),
                (-3_121_270, -2_505_215),
                (-2_921_025, 7_225_242),
                (-5_112_533, 1_560_531),
            ],
        ),
    ] {
        eq.configure(FIVE_BAND, rate, 2);
        assert!(eq.is_active());
        for (frame, (left, right)) in expected.into_iter().enumerate() {
            let input_l = if frame == 0 { 1 << 30 } else { 0 };
            let input_r = if frame == 2 { -(1 << 29) } else { 0 };
            assert_eq!(eq.sample(0, input_l), left, "{rate} Hz frame {frame} L");
            assert_eq!(eq.sample(1, input_r), right, "{rate} Hz frame {frame} R");
        }
    }
}

#[test]
fn legacy_preamp_saturates_and_shifts_negative_samples() {
    let mut eq = Eq::default();
    eq.configure("preamp 6\npeak 2500 0.7 0\n", 44_100, 2);
    for (i, (input, expected)) in [
        (i32::MAX, i32::MAX),
        (i32::MIN, i32::MIN),
        (1_000_000_000, 1_995_262_324),
        (-1_000_000_000, -1_995_262_325),
        (0, 0),
        (0, 0),
        (100, 199),
        (-100, -200),
    ]
    .into_iter()
    .enumerate()
    {
        assert_eq!(eq.sample(i & 1, input), expected);
    }
}

#[test]
fn legacy_section_saturates_before_feedback() {
    let mut eq = Eq::default();
    eq.configure("highshelf 6000 0.7 12", 44_100, 2);
    for (i, (input, expected)) in [
        (i32::MAX, i32::MAX),
        (i32::MIN, i32::MIN),
        (0, i32::MIN),
        (0, i32::MAX),
        (0, 823_069_567),
        (0, -823_069_569),
        (100, 868_880_259),
        (-100, -868_880_261),
    ]
    .into_iter()
    .enumerate()
    {
        assert_eq!(eq.sample(i & 1, input), expected);
    }
}

#[test]
fn bypass_preamp_only_and_invalid_setup_are_bit_exact() {
    let mut eq = Eq::default();
    for (configuration, rate, channels) in [
        ("", 44_100, 2),
        ("preamp -8", 44_100, 2),
        ("bypass 1\nlowshelf 120 .7 3", 48_000, 2),
        ("bypass 1\nbypass nan\nlowshelf 120 .7 3", 48_000, 2),
        ("lowpass 22000 0.7", 44_100, 2),
        ("lowshelf 0 .7 3", 48_000, 2),
        ("lowshelf NaN 0.7 3", 48_000, 2),
        ("lowshelf 120 0.7 +Inf", 48_000, 2),
        ("peak 4000 0.7 1e307", 48_000, 2),
        (FIVE_BAND, 0, 2),
        (FIVE_BAND, 44_100, 0),
        (FIVE_BAND, 44_100, 9),
    ] {
        eq.configure(FIVE_BAND, 44_100, 2);
        assert_eq!(eq.sample(0, 1 << 30), 590_914_520);
        eq.configure(configuration, rate, channels);
        assert!(!eq.is_active(), "{configuration}");
        assert_eq!(eq.sample(0, i32::MIN), i32::MIN, "{configuration}");
        assert_eq!(eq.sample(1, i32::MAX), i32::MAX, "{configuration}");
    }
}

#[test]
fn section_limit_counts_requested_even_if_design_is_skipped() {
    let conf = "\
peak 0 .7 1
peak 1000 .7 0
peak 1000 .7 0
peak 1000 .7 0
peak 1000 .7 0
peak 1000 .7 0
peak 1000 .7 0
peak 1000 .7 0
lowshelf 120 .7 18
";
    let mut eq = Eq::default();
    eq.configure(conf, 44_100, 2);
    assert_eq!(eq.count, 7);
    assert_eq!(eq.sample(0, 999_999), 999_999);
    assert_eq!(eq.sample(1, -999_999), -999_999);
}

#[test]
fn valid_tokens_and_last_setting_take_effect() {
    let mut eq = Eq::default();
    eq.configure(
        "\t# note\r\nbypass 1\r\nbypass 0\npreamp 30\npreamp -6\npeak 1000 .7 # no gain\n",
        48_000,
        2,
    );
    assert!(eq.is_active());
    assert_eq!(eq.sample(0, 1 << 30), 538_145_664);
    assert_eq!(eq.sample(1, -(1 << 30)), -538_145_664);

    let too_long = ["peak 1000 .7 3", &" ".repeat(MAX_CONFIG_LINE)].concat();
    eq.configure(&too_long, 48_000, 2);
    assert!(!eq.is_active());
}

#[test]
fn q24_rounding_and_coefficients_are_bounded() {
    let scale = f64::from(QONE);
    assert_eq!(to_q(0.5 / scale), 0);
    assert_eq!(to_q(1.5 / scale), 2);
    assert_eq!(to_q(-1.5 / scale), -2);
    assert_eq!(to_q(8.0), QMAX);
    assert_eq!(to_q(-8.0), -QMAX);
    assert_eq!(to_q(8.0001), 0);
    assert_eq!(to_q(-8.0001), 0);
    assert_eq!(to_q(f64::NAN), 0);
}

#[test]
fn legacy_numeric_forms_require_a_complete_finite_token() {
    assert_eq!(number("+1.25e1"), Some(12.5));
    assert_eq!(number("0x1.8p+2"), Some(6.0));
    assert_eq!(number(".707"), Some(0.707));
    assert_eq!(number("6dB"), None);
    assert_eq!(number("1e"), None);
    assert_eq!(number(""), None);
    assert_eq!(number("NaN"), None);
    assert_eq!(number("+Inf"), None);
    assert_eq!(number("1\0"), None);
}
