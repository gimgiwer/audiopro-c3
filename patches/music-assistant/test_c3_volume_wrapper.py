"""Run the public shell entry point with an offline SSH stand-in."""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "c3_volume.sh"
CONTAINER_ID = "ab" * 32


def test_wrapper_checks_host_and_restarts_same_id_only_on_success(
    tmp_path: Path,
) -> None:
    ssh = tmp_path / "ssh"
    log = tmp_path / "ssh.log"
    incoming = tmp_path / "incoming.py"
    ssh.write_text(
        """#!/bin/sh
set -eu
strict=no
while [ "$1" != "--" ]; do
    if [ "$1" = "StrictHostKeyChecking=yes" ]; then
        strict=yes
    fi
    shift
done
[ "$strict" = yes ] || exit 99
shift
[ "$1" = "fixture-ha" ] || exit 98
shift
printf '%s\n' "$1" >>"$SSH_LOG"
case "$1" in
    "docker inspect "*) printf '%s\n' "$TEST_CONTAINER_ID" ;;
    "docker exec "*) cat >"$TEST_INCOMING"; exit "$TEST_INSTALL_STATUS" ;;
    "docker restart "*) ;;
    *) exit 97 ;;
esac
"""
    )
    ssh.chmod(0o700)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "HA_HOST": "fixture-ha",
        "CONTAINER": "fixture-ma",
        "SSH_LOG": str(log),
        "TEST_INCOMING": str(incoming),
        "TEST_CONTAINER_ID": CONTAINER_ID,
        "TEST_INSTALL_STATUS": "0",
    }

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(SCRIPT), *args],
            env=env,
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )

    inspect = "docker inspect --type container --format '{{.Id}}' 'fixture-ma'"

    def execute(action: str) -> str:
        return f"docker exec -i '{CONTAINER_ID}' /app/venv/bin/python -B - '{action}'"

    assert run("--check").returncode == 0
    assert log.read_text().splitlines() == [inspect, execute("--check")]
    assert incoming.read_bytes() == (ROOT / "c3_volume.py").read_bytes()
    log.unlink()
    env["TEST_INSTALL_STATUS"] = "2"
    assert run("--apply", "--restart").returncode == 2
    assert log.read_text().splitlines() == [inspect, execute("--apply")]
    log.unlink()
    env["TEST_INSTALL_STATUS"] = "0"
    assert run("--rollback", "--restart").returncode == 0
    assert log.read_text().splitlines() == [
        inspect,
        execute("--rollback"),
        f"docker restart '{CONTAINER_ID}'",
    ]
