use super::*;

const RUNNING: &str = "state: RUNNING\nowner_pid   : 5621\ntrigger_time: 62.891\n\
                      appl_ptr    : 0\nhw_ptr      : 55000\n";

#[test]
fn route_ignores_connected_networks_and_chooses_lowest_metric() {
    let routes = "\
Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT
br-lan 0000000A 00000000 0001 0 0 0 000000FF 0 0 0
wlan0 00000000 0100000A 0003 0 0 20 00000000 0 0 0
eth0 00000000 0100000A 0003 0 0 10 00000000 0 0 0
eth1 00000000 0100000A 0003 0 0 10 00000000 0 0 0
";
    assert_eq!(lowest_default_route(routes), Some("eth0"));
    assert_eq!(
        lowest_default_route("br-lan 00000 0 1 0 0 1 FFFF 0 0 0\n"),
        None
    );
    assert_eq!(lowest_default_route("eth0 0 0 0 0"), None);
}

#[test]
fn running_requires_real_counters_and_resolves_only_known_services() {
    let sample = Stream::parse(RUNNING).unwrap();
    assert_eq!((sample.hw, sample.tid), (55000, 5621));
    assert_eq!(&sample.trigger[..6], b"62.891");
    assert_eq!(Stream::parse("closed\n"), None);
    assert_eq!(
        Stream::parse(&format!("{RUNNING}tstamp: 401.25\n")),
        Stream::parse(&format!("{RUNNING}tstamp: 406.25\n"))
    );
    assert_eq!(
        Stream::parse("state: DRAINING\nhw_ptr: 12\ntstamp: 30.1\n"),
        None
    );
    assert_eq!(Stream::parse("state: RUNNING\nowner_pid: 52\n"), None);
    assert_eq!(service("squeezelite\n"), Some("squeezelite"));
    assert_eq!(service("shairport-sync\n"), Some("shairport-sync"));
    assert_eq!(service("librespot\n"), Some("librespot"));
    assert_eq!(service("tokio-runtime-w\n"), None);
    assert_eq!(service("squeezelite;anything"), None);
}

#[test]
fn stall_recovers_after_six_identical_samples_and_stops_after_three_retries() {
    let mut stall = Stall::default();
    let stream = Stream::parse(RUNNING);
    let resolve = |tid| {
        assert_eq!(tid, 5621);
        Some(("squeezelite", 5580))
    };

    for t in (121..151).step_by(5) {
        assert_eq!(
            stall.check(t, stream, |_| panic!("called before frozen")),
            None
        );
    }
    for (time, attempt) in [(151, 1), (271, 2), (391, 3)] {
        assert_eq!(
            stall.check(time, stream, resolve),
            Some(StallAction::Recover {
                service: "squeezelite",
                owner: 5580,
                attempt
            })
        );
        for t in ((time + 5)..(time + 120)).step_by(5) {
            assert_eq!(
                stall.check(t, stream, |_| panic!("called in cooldown")),
                None
            );
        }
    }
    assert_eq!(
        stall.check(511, stream, |_| panic!("called after limit")),
        Some(StallAction::Exhausted)
    );
    assert_eq!(
        stall.check(631, stream, |_| panic!("called after limit")),
        None
    );
    let moved = stream.map(|s| Stream { hw: 55001, ..s });
    assert_eq!(stall.check(636, moved, resolve), None);
    assert_eq!(stall.check(641, None, resolve), None);
    assert_eq!(stall.tries, 0);
}

#[test]
fn zero_hw_and_unknown_owner_never_get_an_early_or_unbound_restart() {
    let mut stall = Stall::default();
    let stream = Stream::parse(RUNNING).map(|s| Stream { hw: 0, ..s });
    for t in (121..181).step_by(5) {
        assert_eq!(
            stall.check(t, stream, |_| panic!("zero pointer needs twelve ticks")),
            None
        );
    }
    assert_eq!(
        stall.check(181, stream, |_| None),
        Some(StallAction::Unknown { tid: 5621 })
    );
    assert_eq!(stall.tries, 0);
}

#[test]
fn held_duck_lock_and_paused_players_never_get_unducked() {
    let folder = std::env::temp_dir().join(format!("mcud-duck-test-{}", std::process::id()));
    std::fs::create_dir(&folder).unwrap();
    let path = folder.join("lock");
    let paused = folder.join("paused");
    std::fs::write(&paused, b"\tairplay\r\n squeeze  not_tts ").unwrap();

    let file = std::fs::File::create_new(&path).unwrap();
    file.try_lock().unwrap();
    for_abandoned_ducks_at(&path, &paused, true, |_| panic!("live duck lock"));
    file.unlock().unwrap();

    let mut seen = Vec::new();
    for_abandoned_ducks_at(&path, &paused, true, |name| seen.push(name));
    assert_eq!(seen, ["Spotify", "Music", "TTS", "Alarm", "Timer", "UPnP"]);
    drop(file);
    std::fs::remove_file(path).unwrap();
    std::fs::remove_file(paused).unwrap();
    std::fs::remove_dir(folder).unwrap();
}

#[test]
fn retry_budget_survives_reopen_until_the_new_stream_advances() {
    let mut stall = Stall::default();
    let stream = Stream::parse(RUNNING).unwrap();
    let resolve = |_| Some(("squeezelite", 5580));
    for (begin, expected) in [(150, 1), (270, 2), (390, 3)] {
        let stream = Stream {
            tid: stream.tid + expected,
            ..stream
        };
        assert_eq!(stall.check(begin - 5, None, resolve), None);
        for t in (begin..begin + 30).step_by(5) {
            assert_eq!(stall.check(t, Some(stream), resolve), None);
        }
        assert_eq!(
            stall.check(begin + 30, Some(stream), resolve),
            Some(StallAction::Recover {
                service: "squeezelite",
                owner: 5580,
                attempt: expected as u8,
            })
        );
    }
    let reopened = Stream {
        tid: stream.tid + 4,
        ..stream
    };
    assert_eq!(stall.check(505, None, resolve), None);
    for t in (510..540).step_by(5) {
        assert_eq!(stall.check(t, Some(reopened), resolve), None);
    }
    assert_eq!(
        stall.check(540, Some(reopened), resolve),
        Some(StallAction::Exhausted)
    );
    let moving = Stream {
        hw: 55001,
        ..reopened
    };
    assert_eq!(stall.check(545, Some(moving), resolve), None);
    assert_eq!(stall.tries, 0);
}
