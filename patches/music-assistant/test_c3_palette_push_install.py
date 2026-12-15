"""Palette push installation, exact rollback and quiet failure on disposable files."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace as NS

import c3_palette_push_install as install
import c3_palette_push_stage as stage
import pytest
from test_c3_status_install import current, palette_stack  # noqa: F401 - shared fixtures


@pytest.fixture
def ready(current, tmp_path):  # noqa: F811
    status = install.status
    assert (
        status.action_at(
            "apply",
            current.root,
            current.data,
            current.mac,
            current.event_bundle,
            lambda: None,
        )
        == 0
    )
    # The shared status fixture leaves an intentionally unrelated placeholder,
    # not an actual key. No read/delete of any real pairing file.
    (current.data / install.PAIR).unlink()
    stage_out = tmp_path / "push-installer-stage"
    assert stage.stage(current.root, stage_out) == install.STAGE
    current.stage = stage_out
    current.push_bundle = {p: (stage_out / p).read_bytes() for p in install.STAGE}
    current.status_provider = current.provider.read_bytes()
    current.record = current.mac.replace(":", "").encode() + b" " + b"11" * 32 + b"\n"
    current.companions = {
        p: (p.stat().st_ino, p.read_bytes())
        for p in (
            *(current.root / p for p in status.FILES if p != install.PROVIDER),
            current.root / status.stage.HELPER,
            current.data / status.lms.PLAYER_FILE,
            current.data / status.BACKUP_DIR / status.BACKUP_FILE,
            current.backup,
        )
    }
    return current


def action(f, op, record=None, gate=lambda: None):
    return install.action_at(
        op,
        f.root,
        f.data,
        f.mac,
        f.push_bundle if op == "apply" else None,
        gate,
        record,
    )


@pytest.mark.parametrize("with_pair", (False, True))
def test_round_trip_preserves_native_event_transport_and_pair_rules(ready, with_pair):
    f = ready
    pair = f.data / install.PAIR
    if with_pair:
        install._new_private(pair, f.record)
    assert action(f, "check") == 0
    assert action(f, "apply", None if with_pair else f.record) == 0
    seen = install.disk(f.root, f.data, f.mac)
    assert seen.kind == "push" and seen.paired
    assert pair.read_bytes() == f.record and pair.stat().st_mode & 0o777 == 0o600
    inode = f.provider.stat().st_ino
    assert (
        action(f, "apply", gate=lambda: pytest.fail("no-op must not request quiet"))
        == 0
    )
    assert f.provider.stat().st_ino == inode
    with pytest.raises(ValueError, match="No-op"):
        action(f, "apply", f.record)
    assert action(f, "rollback") == 0
    assert f.provider.read_bytes() == f.status_provider
    assert (f.root / install.HELPER).exists() is False
    assert pair.exists() is with_pair
    if with_pair:
        assert pair.read_bytes() == f.record
    assert {p: (p.stat().st_ino, p.read_bytes()) for p in f.companions} == f.companions
    assert f.record not in (f.data / install.BACKUP / install.ORIGINAL).read_bytes()


@pytest.mark.parametrize("which", ("marker", "pair", "helper", "provider"))
@pytest.mark.parametrize("after", (False, True))
def test_partial_stage_restores_known_original(ready, monkeypatch, which, after):
    f = ready
    write = install.palette.write_file
    label = {
        "marker": install.ENROLLMENT,
        "pair": install.PAIR,
        "helper": install.HELPER.name,
        "provider": install.PROVIDER.name,
    }[which]
    injected = False

    def broken(path, *args):
        nonlocal injected
        if not injected and path.name == label:
            injected = True
            if after:
                write(path, *args)
            raise OSError("disposable injected stage failure")
        write(path, *args)

    monkeypatch.setattr(install.palette, "write_file", broken)
    with pytest.raises(OSError, match="disposable"):
        action(f, "apply", f.record)
    assert install.disk(f.root, f.data, f.mac).kind == "events"
    assert not (f.data / install.PAIR).exists()
    assert f.provider.read_bytes() == f.status_provider


def test_foreign_key_is_never_replaced_or_revoked(ready):
    f = ready
    pair = f.data / install.PAIR
    install._new_private(pair, f.record)
    with pytest.raises(ValueError, match="never overwrite"):
        action(f, "apply", f.record)
    pair.unlink()
    assert action(f, "apply", f.record) == 0
    pair.unlink()
    foreign = f.record.replace(b"11" * 32, b"aa" * 32)
    install._new_private(pair, foreign)
    with pytest.raises(ValueError, match="Foreign"):
        action(f, "rollback")
    assert (
        pair.read_bytes() == foreign
        and f.provider.read_bytes() == f.push_bundle[install.PROVIDER]
    )


@pytest.mark.parametrize("already_absent", (False, True))
def test_withdraw_enrollment_without_restart_or_music_gate(ready, already_absent):
    f = ready
    pair = f.data / install.PAIR
    assert action(f, "apply", f.record) == 0
    if already_absent:
        pair.unlink()
    before = f.provider.stat().st_ino
    assert (
        action(
            f, "revoke-enrollment", gate=lambda: pytest.fail("must not query playback")
        )
        == 0
    )
    state = install.disk(f.root, f.data, f.mac)
    assert state.kind == "push" and not state.paired and state.enrollment is None
    assert f.provider.stat().st_ino == before and not pair.exists()


def test_busy_and_changed_guard_refuses_before_mutation(ready):
    f = ready

    def paused():
        raise ValueError("other Spotify session still paused")

    with pytest.raises(ValueError, match="still paused"):
        action(f, "apply", f.record, paused)
    assert not (f.data / install.BACKUP).exists()
    assert not (f.data / install.PAIR).exists()
    companion = f.root / install.status.stage.HELPER
    companion.write_bytes(companion.read_bytes() + b"\n")
    with pytest.raises(ValueError):
        action(f, "apply", f.record)
    assert f.provider.read_bytes() == f.status_provider


def test_exact_worker_executes_and_pair_is_not_in_receipt(ready):
    f = ready
    worker = install.program(f.push_bundle, f.record)
    compile(worker, "<secure transfer>", "exec")
    # Execute the loader in a child, replacing only actual device discovery.
    assembly, _ = worker.rsplit(b"\nsys.exit(", 1)
    actor = f"""
module.volume.installed_package_root = lambda: module.Path({str(f.root)!r})
module.Path = lambda x: __import__('pathlib').Path({
        str(f.data)!r
    }) if x == '/data' else __import__('pathlib').Path(x)
module.status.native_peers = lambda *a, **k: None
module.status.spotify_idle = lambda *a, **k: None
sys.exit(module.remote_main('apply', {f.mac!r}, '192.0.2.42', {
        {p.as_posix(): data for p, data in f.push_bundle.items()}!r
    }, {f.record!r}))
"""
    reply = subprocess.run(
        [install.sys.executable, "-I", "-B", "-"],
        input=assembly + actor.encode(),
        capture_output=True,
        check=True,
    )
    assert b"push; changed=1; reload=1; paired=1" in reply.stdout
    assert f.record not in reply.stdout + reply.stderr
    assert install.disk(f.root, f.data, f.mac).kind == "push"


@pytest.mark.parametrize("mutation", ("no-op", "busy", "restart-unknown", "ready"))
def test_host_transaction_never_restarts_a_noop_or_busy_state(
    ready, monkeypatch, capsys, mutation
):
    f = ready
    tag = "a" * 64
    artifact = f.stage / "synthetic-tested-mips"
    header = bytearray(52)
    header[:6], header[18:20] = b"\x7fELF\x01\x01", b"\x08\x00"
    artifact.write_bytes(bytes(header) + b"c3pal2 c3pstate2 c3listen1")
    digest = install.volume.digest(artifact.read_bytes())
    monkeypatch.setattr(install, "C3_PUSH_PAIR", (digest, tag))
    monkeypatch.setattr(
        install.sys,
        "argv",
        [
            "install",
            "--apply",
            "--expect-container-id",
            tag,
            "--player-mac",
            f.mac,
            "--expect-c3-peer",
            "192.0.2.42",
            "--stage",
            str(f.stage),
            "--paired-rust",
            str(artifact),
            "--pinned-client-sha256",
            digest,
            "--pinned-init-sha256",
            tag,
            "--owner-opt-in",
            "--quiet-window-confirmed",
            "--restart",
        ],
    )
    pinned = (tag, 12, 0)
    monkeypatch.setattr(install.status, "container_generation", lambda *_: pinned)
    calls = []

    def stage_worker(host, argv, payload):
        assert host == "ha" and argv[3] == tag and payload
        op = argv[-3]
        calls.append(op)
        if op == "apply":
            bit = b"0" if mutation == "no-op" else b"1"
            return NS(
                returncode=0,
                stderr=b"",
                stdout=b"MA 2.10.16, aioslimproto 3.2.3\nC3 palette push disk: push; changed="
                + bit
                + b"; reload="
                + bit
                + b"; paired=0\n",
            )
        return NS(
            returncode=int(op == "idle-push-0" and mutation == "busy"),
            stdout=b"",
            stderr=b"",
        )

    def verify(host, container, before, ready_fn):
        assert (host, container, before) == (
            "ha",
            "app_d5369777_music_assistant",
            pinned,
        )
        calls.append("one-restart")
        return mutation != "restart-unknown" and ready_fn()

    monkeypatch.setattr(install.ssh, "ssh", stage_worker)
    monkeypatch.setattr(install, "c3_gate", lambda *_, **__: None)
    monkeypatch.setattr(install.status, "wait_restart", verify)
    check = {
        "no-op": (0, ["apply"]),
        "busy": (2, ["apply", "idle-push-0"]),
        "restart-unknown": (3, ["apply", "idle-push-0", "one-restart"]),
        "ready": (0, ["apply", "idle-push-0", "one-restart", "ready-push-0"]),
    }
    count, commands = check[mutation]
    assert install.main() == count and calls == commands
    if mutation == "restart-unknown":
        assert "no retry" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("op", "receipt", "code"),
    (
        ("check", b"events; changed=0; reload=0; paired=0\n", 0),
        ("check", b"events; changed=1; reload=0; paired=0\n", 2),
        ("revoke-enrollment", b"push; changed=1; reload=0; paired=0\n", 0),
        ("revoke-enrollment", b"push; changed=1; reload=1; paired=0\n", 2),
    ),
)
def test_exact_live_version_prelude_for_read_and_revoke(monkeypatch, op, receipt, code):
    ident = "a" * 64
    monkeypatch.setattr(
        install.sys,
        "argv",
        [
            "install",
            "--" + op,
            "--expect-container-id",
            ident,
            "--player-mac",
            "02:00:00:00:00:42",
            "--expect-c3-peer",
            "192.0.2.42",
        ],
    )
    monkeypatch.setattr(
        install.status, "container_generation", lambda *_: (ident, 12, 0)
    )
    monkeypatch.setattr(install, "c3_gate", lambda *_, **__: None)
    monkeypatch.setattr(
        install.status,
        "wait_restart",
        lambda *_, **__: pytest.fail("unexpected restart"),
    )
    line = b"C3 palette push disk: " + receipt
    for prelude, expected in (
        (b"MA 2.10.16, aioslimproto 3.2.3\n", code),
        (b"", 2),
        (b"MA 2.10.16, aioslimproto 3.2.2\n", 2),
        (b"unsolicited\nMA 2.10.16, aioslimproto 3.2.3\n", 2),
    ):
        monkeypatch.setattr(
            install.ssh,
            "ssh",
            lambda *_, _prelude=prelude: NS(
                returncode=0, stdout=_prelude + line, stderr=b""
            ),
        )
        assert install.main() == expected
