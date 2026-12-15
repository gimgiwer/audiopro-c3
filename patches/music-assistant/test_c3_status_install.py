"""Disposable disk and mocked peer/restart rehearsals. No devices or network."""

from __future__ import annotations

import errno
import hashlib
import re
import subprocess
from datetime import datetime
from pathlib import Path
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
        lambda: ([crash(), daemon(), crash(SECOND + "/crashpad"), daemon(SECOND)], []),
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


@pytest.fixture
def restricted_soloist(tmp_path, monkeypatch):
    executable = tmp_path / "soloist" / "soloist"
    executable.parent.mkdir()
    executable.write_bytes(b"fixture exact Spotify release")
    executable.chmod(0o755)
    monkeypatch.setattr(install, "SOLOIST_BINARY", executable)
    monkeypatch.setattr(
        install,
        "SOLOIST_RESTRICTED_SHA",
        hashlib.sha256(executable.read_bytes()).hexdigest(),
    )
    storage = tmp_path / "spotify_connect"
    monkeypatch.setattr(install, "SOLOIST_STORAGE", storage)
    proc = tmp_path / "proc"

    def create(pid, instance, *, crashpad=False):
        data = storage / instance / "soloist-data"
        data.mkdir(parents=True, exist_ok=True)
        path = proc / str(pid)
        path.mkdir(parents=True)
        argv = (
            crash(str(data / "crashpad"), str(executable))
            if crashpad
            else daemon(str(data), str(executable))
        )
        (path / "cmdline").write_bytes(("\0".join(argv) + "\0").encode())
        (path / "comm").write_text("soloist\n")
        (path / "stat").write_text(f"{pid} (soloist) S " + "1 " * 18 + "71 0 0\n")
        return path, data

    real_stat = Path.stat

    def deny(self, *args, **kwargs):
        if self.is_relative_to(proc) and self.name == "exe":
            raise PermissionError(errno.EACCES, "restricted kernel proc link")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", deny)
    scan = install._soloist_processes
    monkeypatch.setattr(install, "_soloist_processes", lambda: scan(proc))
    # Fixture data uses a disposable root, but otherwise the same path grammar.
    real_below = install._below
    monkeypatch.setattr(
        install,
        "_below",
        lambda raw, root: real_below(raw, tmp_path if root == Path("/data") else root),
    )
    selected = "spotify_connect_02_00_00_00_00_42"
    create(60, selected, crashpad=True)
    direct, direct_data = create(61, selected)
    _, other_data = create(62, "spotify_connect_syncgroup_fixture")
    return NS(
        create=create,
        direct=direct,
        direct_data=direct_data,
        other_data=other_data,
        exe=executable,
        proc=proc,
        real_stat=real_stat,
        selected=selected,
    )


def _mock_soloist_status(monkeypatch, response=lambda *_: b'{"is_active":false}'):
    arguments = []

    def status(argv, **kwargs):
        arguments.append(argv)
        return subprocess.CompletedProcess(argv, 0, response(argv, kwargs))

    monkeypatch.setattr(install.subprocess, "run", status)
    return arguments


def test_eacces_fallback_checks_every_daemon_and_still_blocks_paused_other(
    restricted_soloist, monkeypatch
):
    fixture = restricted_soloist
    calls = _mock_soloist_status(monkeypatch)
    install.spotify_idle(FAKE_C3)
    assert sorted(calls) == sorted(
        [str(fixture.exe), "ctl", "now", "--json", "--data-dir", str(data)]
        for data in (fixture.direct_data, fixture.other_data)
    )
    _mock_soloist_status(
        monkeypatch,
        lambda argv, _: (
            b'{"is_active":true,"status":"paused"}'
            if argv[-1] == str(fixture.other_data)
            else b'{"is_active":false}'
        ),
    )
    with pytest.raises(ValueError, match="including if paused"):
        install.spotify_idle(FAKE_C3)


@pytest.mark.parametrize(
    "kind",
    (
        "changed-bytes",
        "symlink",
        "ambiguous",
        "other-exe",
        "eperm",
        "wrong-inode",
        "noncanonical-data",
        "noncanonical-ws",
        "duplicate-data-option",
    ),
)
def test_restricted_fallback_refuses_mismatch_without_running_ctl(
    restricted_soloist, monkeypatch, kind
):
    fixture = restricted_soloist
    if kind == "changed-bytes":
        fixture.exe.write_bytes(b"unknown release")
    elif kind == "symlink":
        target = fixture.exe.with_name("untrusted")
        fixture.exe.rename(target)
        fixture.exe.symlink_to(target)
    elif kind == "ambiguous":
        fixture.create(64, "spotify_connect_syncgroup_fixture")
    elif kind == "other-exe":
        path = fixture.direct / "cmdline"
        path.write_bytes(path.read_bytes().replace(b"/soloist\0", b"/other\0", 1))
    elif kind == "noncanonical-ws":
        path = fixture.direct / "cmdline"
        path.write_bytes(path.read_bytes().replace(b"127.0.0.1:0\0", b"0.0.0.0:0\0"))
    elif kind == "duplicate-data-option":
        path = fixture.direct / "cmdline"
        path.write_bytes(path.read_bytes() + b"--data-dir=/tmp/untrusted\0")
    elif kind in ("eperm", "wrong-inode"):

        def incorrect(self, *args, **kwargs):
            if self.is_relative_to(fixture.proc) and self.name == "exe":
                if kind == "eperm":
                    raise PermissionError(errno.EPERM, "not EACCES")
                return fixture.real_stat(self.with_name("comm"))
            return fixture.real_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", incorrect)
    else:
        target = fixture.direct_data.with_name("untrusted")
        fixture.direct_data.rename(target)
        fixture.direct_data.symlink_to(target, target_is_directory=True)
    calls = _mock_soloist_status(monkeypatch)
    with pytest.raises(ValueError):
        install.spotify_idle(FAKE_C3)
    assert calls == []


def test_restricted_pid_generation_is_rechecked_after_native_status(
    restricted_soloist, monkeypatch
):
    fixture = restricted_soloist

    def replaced(*_):
        src = fixture.direct / "stat"
        src.write_text(src.read_text().replace("71 0 0", "72 0 0"))
        return b'{"is_active":false}'

    _mock_soloist_status(monkeypatch, replaced)
    with pytest.raises(ValueError, match="generation changed"):
        install.spotify_idle(FAKE_C3)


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
