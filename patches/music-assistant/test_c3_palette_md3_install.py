"""Exact MD3 vendor and transaction rehearsals, using disposable MA fixtures."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace as NS

import c3_palette_md3_install as install
import pytest
from test_c3_palette_push_install import current, palette_stack, ready  # noqa: F401 - shared fixtures


@pytest.fixture
def assets():
    wheel, license_file = os.environ.get("MD3_WHEEL"), os.environ.get("MD3_APACHE")
    if not wheel or not license_file:
        pytest.skip("set MD3_WHEEL and MD3_APACHE to the exact pinned local artifacts")
    return Path(wheel).read_bytes(), Path(license_file).read_bytes()


@pytest.fixture
def deployed(ready, assets, ma_fixture, tmp_path, monkeypatch):  # noqa: F811
    f = ready
    base = install.base
    assert (
        base.action_at("apply", f.root, f.data, f.mac, f.push_bundle, lambda: None) == 0
    )
    rel = install.stage.IMAGE_MODEL
    (f.root / rel.parent).mkdir(parents=True, exist_ok=True)
    for path in (rel, rel.with_name("colors.py")):
        (f.root / path).write_bytes(
            (ma_fixture / "art-palette-proof/upstream" / path).read_bytes()
        )
    f.md3stage = tmp_path / "out"
    assert install.stage.stage(f.root, f.md3stage) == install.STAGE
    f.bundle = {path: (f.md3stage / path).read_bytes() for path in install.STAGE}
    f.wheel, f.apache = assets
    f.prior = f.provider.read_bytes()
    f.pair = f.data / base.PAIR
    f.vendor = f.data / install.vendor.DIR
    f.selector = f.data / install.SELECTOR
    f.keep = {
        file: (file.stat().st_ino, file.read_bytes())
        for file in (
            *f.companions.keys(),
            f.root / base.HELPER,
            f.data / base.BACKUP / base.ORIGINAL,
            f.root / rel,
        )
    }

    def runtime(path, _):
        # Actual installer records the verified native path; real ABI self-test
        # is independently run in pinned glibc2.41 with no network.
        install.vendor.verify(path)
        assert f.provider.read_bytes() == f.prior and not f.selector.exists()
        assert not f.pair.exists()
        return True

    monkeypatch.setattr(install.vendor, "activate", runtime)
    return f


def act(f, op, *, enroll=False, quiet=lambda: None):
    args = (
        (f.bundle, f.wheel, f.apache, f.record if enroll else None)
        if op == "apply"
        else ()
    )
    return install.action_at(op, f.root, f.data, f.mac, quiet, *args)


def test_one_exact_activation_revoke_and_preserving_rollback(deployed, capsys):
    f = deployed
    assert act(f, "check") == 0
    assert act(f, "apply", enroll=True) == 0
    assert install.disk(f.root, f.data, f.mac).kind == "md3"
    assert f.pair.read_bytes() == f.record
    assert f.selector.read_bytes() == install.SELECT_VALUE
    assert act(f, "apply", quiet=lambda: pytest.fail("no-op must skip quiet")) == 0
    assert "md3; changed=0; reload=0; paired=1" in capsys.readouterr().out
    assert (
        act(
            f,
            "revoke-enrollment",
            quiet=lambda: pytest.fail("revocation needs no audio interruption"),
        )
        == 0
    )
    assert "md3; changed=1; reload=0; paired=0" in capsys.readouterr().out
    assert not f.pair.exists()
    assert act(f, "rollback") == 0
    assert f.provider.read_bytes() == f.prior
    assert not f.vendor.exists() and not f.selector.exists()
    assert {p: (p.stat().st_ino, p.read_bytes()) for p in f.keep} == f.keep


@pytest.mark.parametrize(
    "fail_after",
    [
        "vendor",
        "runtime",
        install.ENROLL,
        install.base.PAIR,
        install.stage.MD3.name,
        install.stage.EXTRACTOR.name,
        install.stage.VENDOR.name,
        install.SELECTOR,
        install.PROVIDER.name,
    ],
)
def test_failure_at_every_write_restores_exact_push(deployed, monkeypatch, fail_after):
    f = deployed
    if fail_after == "runtime":
        monkeypatch.setattr(install.vendor, "activate", lambda *_: False)
    elif fail_after == "vendor":
        orig = install.vendor.install

        def failed_vendor(*args):
            orig(*args)
            raise OSError("after disposable vendor promotion")

        monkeypatch.setattr(install.vendor, "install", failed_vendor)
    else:
        orig = install.base.palette.write_file
        seen = False

        def fail(path, *args):
            nonlocal seen
            orig(path, *args)
            if path.name == fail_after and not seen:
                seen = True
                raise OSError("after disposable stage write")

        monkeypatch.setattr(install.base.palette, "write_file", fail)
    with pytest.raises((OSError, ValueError)):
        act(f, "apply", enroll=True)
    assert install.disk(f.root, f.data, f.mac).kind == "push"
    assert f.provider.read_bytes() == f.prior
    assert not f.pair.exists() and not f.vendor.exists() and not f.selector.exists()


def test_preserves_an_existing_pair_and_fails_closed_for_modified_vendor(
    deployed, monkeypatch
):
    f = deployed
    monkeypatch.setattr(install.vendor, "activate", lambda *_: True)
    install.base._new_private(f.pair, f.record)
    assert act(f, "apply") == 0
    assert act(f, "revoke-enrollment") == 0
    assert f.pair.read_bytes() == f.record
    apache = f.vendor / install.vendor.APACHE
    apache.write_bytes(b"not the pinned license")
    with pytest.raises(ValueError, match="inventory|contents"):
        act(f, "rollback")
    assert f.pair.read_bytes() == f.record and f.selector.exists()


def test_disk_cancellation_checks_original_process_and_revokes_trial_pair(
    deployed, monkeypatch
):
    f = deployed
    assert act(f, "apply", enroll=True) == 0
    monkeypatch.setattr(install, "_process_generation", lambda: 412)
    with pytest.raises(ValueError, match="process changed"):
        install.cancel_disk(f.root, f.data, f.mac, 411)
    assert f.pair.exists() and f.selector.exists()
    assert install.cancel_disk(f.root, f.data, f.mac, 412) == 0
    assert install.disk(f.root, f.data, f.mac).kind == "push"
    assert f.provider.read_bytes() == f.prior
    assert not f.pair.exists() and not f.vendor.exists() and not f.selector.exists()


@pytest.mark.parametrize("case", ("no-op", "busy", "restart-ambiguous", "ready"))
def test_host_one_restart_receipt_with_exact_version(deployed, monkeypatch, case):
    f = deployed
    root = install.base
    ident = "a" * 64
    wheel, license_path = Path(os.environ["MD3_WHEEL"]), Path(os.environ["MD3_APACHE"])
    paired = f.md3stage / "paired"
    paired.write_bytes(b"verified later by exact paired_elf")
    monkeypatch.setattr(root, "paired_elf", lambda *args: root.C3_PUSH_PAIR)
    monkeypatch.setattr(
        install.sys,
        "argv",
        [
            "md3-install",
            "--apply",
            "--expect-container-id",
            ident,
            "--player-mac",
            f.mac,
            "--expect-c3-peer",
            "192.0.2.42",
            "--stage",
            str(f.md3stage),
            "--wheel",
            str(wheel),
            "--google-license",
            str(license_path),
            "--paired-rust",
            str(paired),
            "--owner-opt-in",
            "--quiet-window-confirmed",
            "--restart",
        ],
    )
    pinned = (ident, 12, 0)
    monkeypatch.setattr(root.status, "container_generation", lambda *_: pinned)
    monkeypatch.setattr(root, "c3_gate", lambda *_, **__: None)
    calls = []

    def remote(host, argv, payload):
        assert host == "ha" and argv[3] == ident
        op = argv[-3]
        calls.append(op)
        if op == "apply":
            compile(payload, "<private pipe>", "exec")
            bit = b"0" if case == "no-op" else b"1"
            return NS(
                returncode=0,
                stderr=b"",
                stdout=root.VERSION_LINE
                + b"C3 MD3 disk: md3; changed="
                + bit
                + b"; reload="
                + bit
                + b"; paired=0\nC3 MD3 process generation: 412\n",
            )
        if op == "cancel-412":
            return NS(
                returncode=0,
                stderr=b"",
                stdout=root.VERSION_LINE + b"C3 MD3 disk: push; changed=1; reload=0; "
                b"paired=0\nC3 MD3 process generation: 412\n",
            )
        return NS(
            returncode=int(op == "idle-md3-0" and case == "busy"),
            stdout=b"",
            stderr=b"",
        )

    def restart(host, container, before, verify):
        assert host == "ha" and before == pinned
        calls.append("one-restart")
        return case != "restart-ambiguous" and verify()

    monkeypatch.setattr(root.ssh, "ssh", remote)
    monkeypatch.setattr(root.status, "wait_restart", restart)
    expected = {
        "no-op": (0, ["apply"]),
        "busy": (2, ["apply", "idle-md3-0", "cancel-412"]),
        "restart-ambiguous": (3, ["apply", "idle-md3-0", "one-restart"]),
        "ready": (0, ["apply", "idle-md3-0", "one-restart", "ready-md3-0"]),
    }
    code, events = expected[case]
    assert install.main() == code and calls == events
