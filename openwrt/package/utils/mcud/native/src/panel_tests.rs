use super::*;

struct Replay {
    panel: Panel,
    snapshot: Snapshot,
    actions: Vec<Action>,
}

impl Replay {
    fn new() -> Self {
        Self {
            panel: Panel::default(),
            snapshot: Snapshot {
                sta: 2,
                ra0: 1,
                eth: 1,
                www: 0,
                mic: false,
                visible_volume: 31,
                playing: true,
            },
            actions: Vec::new(),
        }
    }

    fn expect(&mut self, now: u64, frame: &str, actions: &[Action]) {
        self.panel
            .frame(frame.as_bytes(), now, self.snapshot, &mut self.actions);
        assert_eq!(self.actions, actions, "{now}: {frame}");
    }
}

#[test]
fn panel_opcodes_keep_the_same_transport_and_ack_order() {
    use Action::*;
    let mut r = Replay::new();

    r.expect(
        1000,
        "MCU+KEY+001",
        &[Activity, Preset(1), Tx(b"AXX+KEY+RDY\n")],
    );
    r.expect(
        1030,
        "MCU+PLY+PUS",
        &[
            Activity,
            Button(super::Button::PlayPause),
            Transport(super::Transport::Toggle),
        ],
    );
    r.expect(1149, "MCU+KEY+PLPA", &[]);
    r.expect(
        1150,
        "MCU+KEY+PLPA",
        &[
            Activity,
            Button(super::Button::PlayPause),
            Transport(super::Transport::Toggle),
        ],
    );
    r.expect(
        1300,
        "MCU+PRE+004",
        &[
            Activity,
            Button(super::Button::PresetHold(4)),
            Tx(b"AXX+PRE+FF4\n"),
        ],
    );
    r.expect(1420, "MCU+PRE+017", &[Activity, Tx(b"AXX+PRE+FF7\n")]);
    r.expect(1430, "MCU+KEY+017", &[Activity, Tx(b"AXX+KEY+NIL\n")]);
    r.expect(
        1440,
        "MCU+PLY+PRV",
        &[
            Activity,
            Button(super::Button::Prev),
            Transport(super::Transport::Prev),
        ],
    );
    r.expect(
        1450,
        "MCU+PLY+NXT",
        &[
            Activity,
            Button(super::Button::Next),
            Transport(super::Transport::Next),
        ],
    );
    r.expect(
        1460,
        "MCU+PLY-PUS",
        &[
            Activity,
            Button(super::Button::Pause),
            Transport(super::Transport::Pause),
        ],
    );
    r.expect(
        1470,
        "MCU+PLY-PLA",
        &[
            Activity,
            Button(super::Button::Resume),
            Transport(super::Transport::Play),
        ],
    );
    r.expect(1480, "MCU+PLY-STP", &[]);
}

#[test]
fn preset_hold_preserves_the_event_but_does_not_claim_to_save() {
    use Action::{Activity, Button, Tx};

    let mut r = Replay::new();
    let holds: [(&str, &[u8]); 4] = [
        ("MCU+PRE+001", b"AXX+PRE+FF1\n"),
        ("MCU+PRE+002", b"AXX+PRE+FF2\n"),
        ("MCU+PRE+003", b"AXX+PRE+FF3\n"),
        ("MCU+PRE+004", b"AXX+PRE+FF4\n"),
    ];
    for (i, (frame, fail)) in holds.into_iter().enumerate() {
        r.expect(
            1000 + i as u64 * 200,
            frame,
            &[
                Activity,
                Button(super::Button::PresetHold(i as u8 + 1)),
                Tx(fail),
            ],
        );
    }
}

#[test]
fn mcu_mirrors_sources_and_ignores_external_transport() {
    use Action::*;
    let mut r = Replay::new();

    r.expect(
        1000,
        "MCU+M2S+012",
        &[Activity, Source(super::Source::Bluetooth)],
    );
    r.expect(1030, "MCU+PLM+006", &[]);
    r.expect(
        1200,
        "MCU+PLY+PUS",
        &[Activity, Button(super::Button::PlayPause)],
    );
    r.expect(1210, "MCU+PLY-NXT", &[]);
    r.expect(
        1220,
        "MCU+PLY+NXT",
        &[Activity, Button(super::Button::Next)],
    );
    r.expect(1230, "MCU+M2S+013", &[Activity, Source(super::Source::Aux)]);
    r.expect(1260, "MCU+PLM+012", &[]);
    r.expect(1290, "MCU+PLM+GET", &[Report(Tag::Plm, 5)]);
    r.expect(1300, "MCU+PLM+004", &[]);
    r.expect(
        1400,
        "MCU+M2S+011",
        &[
            Activity,
            Source(super::Source::Wifi),
            Tx(b"AXX+M2S+007\n"),
            Tx(b"AXX+M2S+011\n"),
        ],
    );
    r.expect(1410, "MCU+PLM+000", &[]);
    r.expect(
        1500,
        "MCU+S2M+011",
        &[Tx(b"AXX+S2M+007\n"), Tx(b"AXX+S2M+011\n")],
    );
    r.expect(1600, "MCU+S2M+008", &[Activity, Tx(b"AXX+POW+000\n")]);
    r.expect(1700, "MCU+M2S+008", &[Activity, Tx(b"AXX+POW+000\n")]);
    assert_eq!(r.panel.source, super::Source::Wifi);
}

#[test]
fn fresh_wifi_requires_plm_on_each_uart_connection() {
    use Action::*;
    let mut r = Replay::new();

    assert_eq!(r.panel.confirmed_source(), None);
    r.expect(20, "MCU+M2S+001", &[]);
    r.expect(30, "MCU+PLM+GET", &[Report(Tag::Plm, 0)]);
    r.expect(
        40,
        "MCU+M2S+011",
        &[Tx(b"AXX+M2S+007\n"), Tx(b"AXX+M2S+011\n")],
    );
    r.expect(50, "MCU+PLM+00", &[]);
    assert_eq!(r.panel.confirmed_source(), None);
    r.expect(60, "MCU+PLM+000", &[]);
    assert_eq!(r.panel.confirmed_source(), Some(super::Source::Wifi));
    r.expect(70, "MCU+PLM+000", &[]);
    assert_eq!(r.panel.confirmed_source(), Some(super::Source::Wifi));
    r.panel.forget_confirmed_source();
    r.expect(80, "MCU+M2S+001", &[]);
    assert_eq!(r.panel.confirmed_source(), None);
    r.expect(90, "MCU+PLM+000", &[]);
    assert_eq!(r.panel.confirmed_source(), Some(super::Source::Wifi));
    r.expect(100, "MCU+PLM+002", &[]);
    assert_eq!(r.panel.confirmed_source(), None);
    r.expect(110, "MCU+PLM+000", &[]);
    r.expect(120, "MCU+M2S+013", &[Activity, Source(super::Source::Aux)]);
    assert_eq!(r.panel.confirmed_source(), None);
    r.expect(130, "MCU+PLM+005", &[]);
    assert_eq!(r.panel.confirmed_source(), Some(super::Source::Aux));
}

#[test]
fn cold_start_volume_restore_is_not_a_button_press() {
    use Action::*;
    let mut r = Replay::new();
    assert_eq!(r.panel.sync_volume(56, 600, false), Some(56));
    r.panel.defer_cold_volume_sync(600);
    r.expect(1200, "MCU+VOL+056", &[]);
    r.expect(2700, "MCU+VOL+050", &[]);
    r.expect(3700, "MCU+VOL+050", &[]);
    assert_eq!(r.panel.volume_sync_delay(5599), 1);
    assert_eq!(r.panel.volume_sync_delay(5600), 0);
    assert_eq!(r.panel.sync_volume(56, 5600, false), Some(56));
    r.expect(
        6100,
        "MCU+VOL+054",
        &[Activity, AdjustVolume(-1), Button(super::Button::VolDown)],
    );
}

#[test]
fn volume_counter_echo_defer_and_large_jumps() {
    use Action::*;
    let mut r = Replay::new();
    r.expect(4000, "MCU+VOL+020", &[]);
    r.expect(4100, "MCU+VOL+GET", &[Report(Tag::Vol, 30)]);
    r.expect(4200, "MCU+VOL+020", &[]);
    r.expect(4250, "MCU+VOL+030", &[]);
    r.expect(
        4500,
        "MCU+VOL+028",
        &[Activity, AdjustVolume(-1), Button(super::Button::VolDown)],
    );
    assert_eq!(r.panel.volume_sync_delay(4500), 1500);
    assert_eq!(r.panel.volume_sync_delay(5999), 1);
    assert_eq!(r.panel.volume_sync_delay(6000), 0);
    r.expect(
        4550,
        "MCU+VOL+038",
        &[Activity, AdjustVolume(5), Button(super::Button::VolUp)],
    );
    r.expect(4600, "MCU+VOL+049", &[]);
    r.expect(4700, "MCU+VOL+049", &[]);
    r.expect(4800, "MCU+VOL+082", &[]);
    r.expect(
        4900,
        "MCU+VOL+079",
        &[Activity, AdjustVolume(-2), Button(super::Button::VolDown)],
    );
    r.expect(5000, "MCU+VOL+101", &[]);
    r.expect(
        5100,
        "MCU+VOL+081",
        &[Activity, AdjustVolume(1), Button(super::Button::VolUp)],
    );
    assert_eq!(r.panel.sync_volume(250, 7200, false), Some(100));
    assert_eq!(r.panel.sync_volume(101, 7300, false), None);
    assert_eq!(r.panel.sync_volume(-1, 7400, false), Some(0));
    assert_eq!(r.panel.sync_volume(1, 7500, true), Some(0));
}

#[test]
fn panel_polls_report_live_snapshot_and_only_power_off_shuts_down() {
    use Action::*;
    let mut r = Replay::new();
    r.expect(1000, "MCU+VER+0109", &[]);
    assert_eq!(r.panel.version, "0109");
    r.expect(1000, "MCU+STA+GET", &[Report(Tag::Sta, 2)]);
    r.expect(1000, "MCU+RA0+GET", &[Report(Tag::Ra0, 1)]);
    r.expect(1000, "MCU+ETH+GET", &[Report(Tag::Eth, 1)]);
    r.expect(1000, "MCU+WWW+GET", &[Report(Tag::Www, 0)]);
    r.expect(1000, "MCU+MIC+GET", &[Report(Tag::Mic, 0)]);
    r.expect(1000, "MCU+SLV+CHK", &[Tx(b"AXX+SLV+NOT\n")]);
    r.expect(1000, "MCU+PLY+GET", &[Tx(b"AXX+PLY+001\n")]);
    r.snapshot.playing = false;
    r.expect(1000, "MCU+PLY+GET", &[Tx(b"AXX+PLY+000\n")]);
    r.expect(1000, "MCU+BAT+OFF", &[Activity, Charge(false)]);
    r.expect(1000, "MCU+PLY-STP", &[]);
    r.expect(1000, "MCU+POW+OFF", &[Shutdown]);
    r.expect(1000, "MCU+KEY+POW:LONG", &[Activity, Shutdown]);
}

#[test]
fn battery_replay_keeps_reports_smoothing_and_charge_events() {
    use Action::*;
    let mut r = Replay::new();
    assert!(r.panel.restore_battery(b"MCU+BAT+017\n"));
    r.expect(
        1000,
        "MCU+BAT+020",
        &[Battery {
            percent: 17,
            alert: None,
        }],
    );
    r.expect(
        1000,
        "MCU+BAT+015",
        &[Battery {
            percent: 15,
            alert: Some(super::BatteryAlert::Low),
        }],
    );
    r.expect(
        1000,
        "MCU+BAT+014",
        &[Battery {
            percent: 14,
            alert: None,
        }],
    );
    r.expect(
        1000,
        "MCU+BAT+LOW",
        &[BatteryAlert(super::BatteryAlert::Low)],
    );
    r.expect(1000, "MCU+BAT++ON", &[Activity, Charge(true)]);
    assert!(r.panel.charging);
    assert!(r.panel.charging_known);
    r.expect(
        1000,
        "MCU+BAT+021",
        &[Battery {
            percent: 21,
            alert: Some(super::BatteryAlert::Normal),
        }],
    );
    r.expect(1000, "MCU+BAT+OFF", &[Activity, Charge(false)]);
    assert!(!r.panel.charging);
    assert_eq!(r.panel.battery_pct, 21);
    r.expect(1000, "MCU+BAT+101", &[]);
    r.expect(1000, "MCU+BAT+???", &[]);
    assert_eq!(r.panel.battery_pct, 21);
}

#[test]
fn effect_names_match_the_legacy_mqtt_ubus_and_player_interfaces() {
    assert_eq!(Source::Wifi.name(), "wifi");
    assert_eq!(Source::Bluetooth.name(), "bluetooth");
    assert_eq!(Source::Aux.name(), "aux");
    assert_eq!(Tag::Plm.as_str(), "PLM");
    assert_eq!(Tag::Vol.as_str(), "VOL");
    assert_eq!(Button::PresetHold(3).name(), "preset_3_hold");
    assert_eq!(Button::VolDown.name(), "vol_down");
    assert!(Button::PlayPause.publish_mqtt());
    assert!(!Button::VolDown.publish_mqtt());
    assert!(!Button::Prev.publish_mqtt());
    assert_eq!(Transport::Toggle.ma_button(), "button play_pause");
    assert_eq!(Transport::Prev.ma_button(), "button rew");
    assert_eq!(Transport::Next.ma_button(), "button fwd");
    assert_eq!(Transport::Toggle.local(), "toggle");
    assert_eq!(Transport::Next.local(), "next");
}

#[test]
fn ma_panel_preset_is_only_opted_in_confirmed_wifi_slots() {
    use PanelPresetRoute::{Ignore, Legacy, MusicAssistant};
    for (slot, slots, owner, source, expected) in [
        (
            2,
            0b0010,
            true,
            Some(Source::Wifi),
            MusicAssistant("button c3_preset_2"),
        ),
        (2, 0b0010, true, None, Ignore),
        (2, 0, true, None, Legacy),
        (1, 0b0010, true, Some(Source::Wifi), Legacy),
        (0, 0b1111, true, Some(Source::Wifi), Ignore),
        (5, 0b1111, true, Some(Source::Wifi), Ignore),
        (2, 0b0010, false, Some(Source::Wifi), Legacy),
        (2, 0b0010, true, Some(Source::Bluetooth), Legacy),
        (2, 0b0010, true, Some(Source::Aux), Legacy),
    ] {
        assert_eq!(panel_preset_route(slot, slots, owner, source), expected);
    }
}

#[test]
fn preset_rpc_never_uses_physical_legacy_fallback_when_ma_owns() {
    use PanelPresetRoute::{Ignore, Legacy, MusicAssistant};

    for source in [None, Some(Source::Bluetooth), Some(Source::Aux)] {
        assert_eq!(rpc_preset_route(2, 0b0010, true, true, source), Ignore);
    }
    for (slot, slots) in [(0, 0b1111), (5, 0b1111), (2, 0), (1, 0b0010)] {
        assert_eq!(
            rpc_preset_route(slot, slots, true, true, Some(Source::Wifi)),
            Ignore
        );
    }
    for (slot, command) in [
        (1, "button c3_preset_1"),
        (2, "button c3_preset_2"),
        (3, "button c3_preset_3"),
        (4, "button c3_preset_4"),
    ] {
        assert_eq!(
            rpc_preset_route(slot, 1 << (slot - 1), true, false, Some(Source::Wifi)),
            MusicAssistant(command)
        );
    }
    assert_eq!(
        rpc_preset_route(2, 0b1111, false, false, Some(Source::Wifi)),
        Ignore
    );
    assert_eq!(rpc_preset_route(2, 0, false, true, None), Legacy);
    assert_eq!(rpc_preset_route(5, 0, false, true, None), Ignore);
}

#[test]
fn wifi_playback_wakes_the_mcu_before_signalling_play() {
    let mut mcu = super::PlaybackMirror::default();
    assert_eq!(
        mcu.update(false, true, true),
        Some(b"AXX+PLY+000\n".as_slice())
    );
    assert_eq!(
        mcu.update(true, true, true),
        Some(b"AXX+POW+000\nAXX+PLY+001\n".as_slice())
    );
    assert_eq!(mcu.update(true, true, true), None);
    assert_eq!(
        mcu.update(false, true, true),
        Some(b"AXX+PLY+000\n".as_slice())
    );
}

#[test]
fn absent_mixer_keeps_play_off_and_non_wifi_start_only_mirrors_play() {
    let mut mcu = super::PlaybackMirror::default();
    assert_eq!(
        mcu.update(true, false, false),
        Some(b"AXX+PLY+000\n".as_slice())
    );
    assert_eq!(mcu.update(true, false, false), None);
    assert_eq!(
        mcu.update(true, true, false),
        Some(b"AXX+PLY+001\n".as_slice())
    );
}

#[test]
fn wifi_start_after_an_active_external_input_still_wakes_the_amplifier() {
    let mut mcu = PlaybackMirror::default();
    mcu.update(true, true, false);
    assert_eq!(
        mcu.update(true, true, true),
        Some(b"AXX+POW+000\nAXX+PLY+001\n".as_slice())
    );
    assert_eq!(mcu.update(true, true, true), None);
}

#[test]
fn standby_notifications_do_not_start_or_stop_transport() {
    let mut r = Replay::new();
    r.expect(1000, "MCU+POW+SAV", &[]);
    assert_eq!(r.panel.standby, Some(true));
    r.expect(1100, "MCU+POW+RES", &[]);
    assert_eq!(r.panel.standby, Some(false));
}
