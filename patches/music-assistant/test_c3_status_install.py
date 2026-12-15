"""Disposable disk and mocked peer/restart rehearsals. No devices or network."""

from __future__ import annotations

import re
import subprocess
from datetime import datetime
from types import SimpleNamespace as NS

import c3_palette_install as palette
import c3_preset_install as ssh
import c3_status_install as install
import c3_status_stage as stage
import c3_volume as volume
import pytest
from test_c3_palette_install import stack as palette_stack  # noqa: F401 - shared pytest fixture

PEER = "192.0.2.42"
OTHER = "02:00:00:00:00:84"


@pytest.fixture
def current(palette_stack, tmp_path):  # noqa: F811 - pytest injects shared fixture
    stack = palette_stack
    palette.action_at("apply", stack.root, stack.data, stack.bundle)
    compiled = tmp_path / "exact-event-stage"
    assert stage.stage(stack.root, compiled) == install.STAGE
    stack.event_bundle = {key: (compiled / key).read_bytes() for key in install.STAGE}
    stack.old = stack.provider.read_bytes()
    field = re.search(rb'^C3_PLAYER_ID = "([a-f0-9:]{17})"$', stack.old, re.MULTILINE)
    assert field is not None
    stack.mac = field[1].decode()
    stack.keep = {
        p: (stack.root / p).read_bytes() for p in install.FILES if p != install.PROVIDER
    }
    stack.previous_rollback = stack.backup.read_bytes()
    return stack


def action(current, name, gate=lambda: None):
    return install.action_at(
        name,
        current.root,
        current.data,
        current.mac,
        current.event_bundle if name == "apply" else None,
        gate,
    )


def test_exact_old_palette_and_v2_restore(current, capsys):
    assert action(current, "check") == 0
    assert action(current, "apply") == 0
    assert install.disk(current.root, current.data, current.mac).kind == "events"
    assert current.provider.stat().st_mode & 0o777 == 0o644
    assert (current.data / install.lms.PLAYER_FILE).stat().st_mode & 0o777 == 0o600
    assert (
        action(current, "apply", lambda: pytest.fail("no-op must not need write gate"))
        == 0
    )
    assert action(current, "rollback") == 0
    assert (
        action(
            current, "rollback", lambda: pytest.fail("no-op must not need write gate")
        )
        == 0
    )
    assert current.provider.read_bytes() == current.old
    assert current.backup.read_bytes() == current.previous_rollback
    assert all(
        (current.root / p).read_bytes() == old for p, old in current.keep.items()
    )
    assert (
        current.pairing.read_text() == "unrelated placeholder, do not inspect or edit\n"
    )
    assert current.settings.read_text() == "untouched fixture setting\n"
    assert capsys.readouterr().out.splitlines()[-5:] == [
        "C3 status disk: palette; changed=0; reload=0",
        "C3 status disk: events; changed=1; reload=1",
        "C3 status disk: events; changed=0; reload=0",
        "C3 status disk: palette; changed=1; reload=1",
        "C3 status disk: palette; changed=0; reload=0",
    ]


@pytest.mark.parametrize("item", ("helper", "provider", "selector"))
@pytest.mark.parametrize("after", (False, True))
def test_rollback_all_three_writes(current, monkeypatch, item, after):
    path = {
        "helper": current.root / stage.HELPER,
        "provider": current.provider,
        "selector": current.data / install.lms.PLAYER_FILE,
    }[item]
    actual = palette.write_file
    hit = False

    def fail(file, *args):
        nonlocal hit
        if file == path and not hit:
            hit = True
            if after:
                actual(file, *args)
            raise OSError("fixture simulated break")
        actual(file, *args)

    monkeypatch.setattr(palette, "write_file", fail)
    with pytest.raises(OSError, match="simulated break"):
        action(current, "apply")
    assert (
        hit and install.disk(current.root, current.data, current.mac).kind == "palette"
    )
    assert current.provider.read_bytes() == current.old
    assert all(
        (current.root / p).read_bytes() == old for p, old in current.keep.items()
    )


def test_partial_recovery_and_different_selector(current):
    install.backup_at(current.data, current.old)
    fake = current.root / stage.HELPER
    fake.write_bytes(current.event_bundle[stage.HELPER])
    assert action(current, "check") == 2
    with pytest.raises(ValueError, match="Known partial"):
        action(current, "apply")
    assert action(current, "rollback") == 0 and not fake.exists()
    action(current, "apply")
    opts = current.data / install.lms.PLAYER_FILE
    opts.write_text(OTHER + "\n")
    with pytest.raises(ValueError, match="Different existing"):
        action(current, "rollback")
    assert opts.read_text() == OTHER + "\n"


def test_busy_or_companion_drift_refuses_before_writing(current):
    def playing():
        raise ValueError("playing")

    with pytest.raises(ValueError, match="playing"):
        action(current, "apply", playing)
    assert install.disk(current.root, current.data, current.mac).kind == "palette"
    path = current.root / volume.BACKEND
    path.write_bytes(b"not exact")
    with pytest.raises(ValueError, match="unexpected source digest"):
        action(current, "apply")
    assert current.provider.read_bytes() == current.old


def test_exact_lms_tokens_scope_and_idle(monkeypatch, current):
    power, mode, ip = 1, "stop", PEER
    calls = []

    def read(q):
        calls.append(q)
        if q.startswith("players"):
            return [
                "players",
                "0",
                "64",
                "count:2",
                "playerindex:0",
                f"playerid:{current.mac}",
                "connected:1",
                "isplaying:0",
                f"ip:{ip}",
                "playerindex:1",
                f"playerid:{OTHER}",
                "connected:1",
                "isplaying:0",
                "ip:192.0.2.84",
            ]
        id_ = q.split()[0]
        if id_ == OTHER:
            return [id_, "status", "-", "0", "tags:", "player_connected:1", "power:0"]
        return [
            id_,
            "status",
            "-",
            "0",
            "tags:",
            "player_connected:1",
            f"power:{power}",
            f"mode:{mode}",
        ]

    monkeypatch.setattr(install, "_read_cli", read)
    install.native_peers(current.mac, PEER, idle=True)
    assert calls == [
        "players 0 64",
        f"{current.mac} status - 0 tags:",
        f"{OTHER} status - 0 tags:",
    ]
    mode = "pause"
    with pytest.raises(ValueError, match="active or paused"):
        install.native_peers(current.mac, PEER, idle=True)
    ip = "192.0.2.50"
    with pytest.raises(ValueError, match="pinned peer"):
        install.native_peers(current.mac, PEER, idle=False)


def test_c3_pairing_requires_actual_old_or_event_hash(monkeypatch):
    fields = f"{install.EVENT_RUST} {install.EVENT_INIT} 1 waiting\n"

    def cmd(*_):
        return subprocess.CompletedProcess("fixture", 0, fields.encode(), b"")

    monkeypatch.setattr(ssh, "ssh", cmd)
    assert (
        install.c3_gate("mock", PEER, op="apply", idle=True)
        == "event-opt-in; runtime feed=waiting"
    )
    with pytest.raises(ValueError, match="Disable the event-only client"):
        install.c3_gate("mock", PEER, op="rollback", idle=True)
    fields = f"{install.OLD_RUST} {install.C3_INIT} 1 waiting\n"
    with pytest.raises(ValueError, match="Rust/init"):
        install.c3_gate("mock", PEER, op="apply", idle=True)


def test_verified_same_id_generation_never_uses_restart_stdout(monkeypatch):
    ident = "0a" * 32
    before = (ident, datetime.fromisoformat("2026-01-01T00:00:00+00:00"), 1)
    states = [before, before, (ident, before[1], 5)]
    seen = []
    monkeypatch.setattr(install, "container_generation", lambda *_: states.pop(0))
    monkeypatch.setattr(install, "time", NS(monotonic=lambda: 0, sleep=lambda _: None))

    def noisy(host, argv):
        seen.append((host, argv))
        raise subprocess.TimeoutExpired("synthetic", 2)

    monkeypatch.setattr(ssh, "ssh", noisy)
    assert install.wait_restart("fixture", "approved", before, lambda: True)
    assert seen == [("fixture", ["docker", "restart", "--timeout", "10", ident])]


def test_remote_payload_compiles_and_no_secret(current):
    data = install.program(current.event_bundle)
    compile(data, "<trusted bundle>", "exec")
    assert b"unrelated placeholder" not in data
    assert b"untouched fixture setting" not in data


FAKE_C3 = "02:00:00:00:00:42"
SOLOIST = "/data/soloist-test/soloist"
DIRECT = "/data/spotify_connect/spotify_connect_02_00_00_00_00_42/soloist-data"
SECOND = "/data/spotify_connect/spotify_connect_02_00_00_00_00_84/soloist-data"


def daemon(path=DIRECT, exe=SOLOIST):
    return [exe, "--data-dir", path, "--ws", "127.0.0.1:0"]


def crash(path=DIRECT + "/crashpad", exe=SOLOIST):
    return [
        exe,
        "--type=crashpad-handler",
        f"--database={path}",
        f"--metrics-dir={path}",
    ]


def test_owned_crash_reporter_does_not_hide_any_daemon(monkeypatch):
    # The helper can occur first in /proc; it never replaces the parent probe.
    calls = []
    active = False
    monkeypatch.setattr(
        install,
        "_soloist_processes",
        lambda: [crash(), daemon(), crash(SECOND + "/crashpad"), daemon(SECOND)],
    )

    def respond(argv, **_):
        calls.append(argv)
        state = (
            b'{"is_active":true,"status":"paused"}'
            if active and argv[-1] == SECOND
            else b'{"is_active":false,"status":"paused"}'
        )
        return subprocess.CompletedProcess(argv, 0, state)

    monkeypatch.setattr(install.subprocess, "run", respond)
    install.spotify_idle(FAKE_C3)
    expected = [daemon()[-3], daemon(SECOND)[-3]]
    assert [a[-1] for a in calls] == expected == [DIRECT, SECOND]
    assert all(a[1:4] == ["ctl", "now", "--json"] for a in calls)
    active = True
    with pytest.raises(ValueError, match="including if paused"):
        install.spotify_idle(FAKE_C3)
    assert [a[-1] for a in calls] == expected * 2


@pytest.mark.parametrize(
    "bad",
    (
        crash(""),
        crash("soloist-data/crashpad"),
        crash(
            SECOND + "/crashpad"
        ),  # Same shape and executable, no parent owns this directory.
        crash(
            exe="/data/another-release/soloist"
        ),  # A different executable cannot claim it.
        crash() + ["--database=" + DIRECT + "/crashpad"],
        crash()[:3]
        + ["--database=" + DIRECT + "/crashpad"],  # Two database args, no metrics.
        crash()[:3] + ["--metrics-dir=" + SECOND + "/crashpad"],
        crash() + ["--data-dir=" + DIRECT],
        crash() + ["--ws", "127.0.0.1:0"],
        crash() + ["--type=crashpad-handler"],
        crash(DIRECT + "/x/../crashpad"),
    ),
)
def test_unverified_crash_reporter_is_not_skipped(bad):
    with pytest.raises(ValueError):
        install.soloist_daemons([daemon(), bad])


@pytest.mark.parametrize(
    "bad",
    (daemon(""), daemon("relative"), daemon()[:-3], daemon() + ["--data-dir", SECOND]),
)
def test_actual_daemon_keeps_strict_path_and_arguments(bad):
    with pytest.raises(ValueError):
        install.soloist_daemons([bad])


def defective(current):
    """Recreate exactly the old installed source, not a bespoke broken copy."""
    action(current, "apply")
    anchor = "\n    async def loaded_in_mass(self) -> None:\n"
    misplaced = "\n" + stage.HOOK.replace(
        "self.slimproto.cli.cli_port is not None", "telnet_port"
    )
    prior = volume.replace(current.old.decode(), anchor, misplaced + anchor)
    prior = volume.replace(prior, stage.STOP, stage.UNHOOK + stage.STOP).encode()
    assert volume.digest(prior) == install.DEFECTIVE_PROVIDER
    current.provider.write_bytes(prior)
    assert (
        install.disk(current.root, current.data, current.mac).kind == "defective-events"
    )
    return prior


def test_repairs_known_defect_provider_only(current):
    defective(current)
    assert action(current, "check") == 2
    paths = (
        current.root / stage.HELPER,
        current.data / install.lms.PLAYER_FILE,
        current.backup,
        current.data / install.BACKUP_DIR / install.BACKUP_FILE,
    )
    before = {p: (p.stat().st_ino, p.read_bytes()) for p in paths}
    assert action(current, "apply") == 0
    assert install.disk(current.root, current.data, current.mac).kind == "events"
    assert {p: (p.stat().st_ino, p.read_bytes()) for p in paths} == before
    assert all(
        (current.root / p).read_bytes() == old for p, old in current.keep.items()
    )
    assert current.provider.read_bytes() == current.event_bundle[install.PROVIDER]


def test_known_defect_can_instead_roll_back_exact_palette(current):
    defective(current)
    assert action(current, "rollback") == 0
    assert current.provider.read_bytes() == current.old
    assert not (current.root / stage.HELPER).exists()
    assert not (current.data / install.lms.PLAYER_FILE).exists()
    assert current.backup.read_bytes() == current.previous_rollback
    assert all(
        (current.root / p).read_bytes() == old for p, old in current.keep.items()
    )


def test_known_defect_repair_fails_without_rewrite_if_peer_becomes_busy(current):
    original = defective(current)

    def playing():
        raise ValueError("playing")

    with pytest.raises(ValueError, match="playing"):
        action(current, "apply", playing)
    assert current.provider.read_bytes() == original
