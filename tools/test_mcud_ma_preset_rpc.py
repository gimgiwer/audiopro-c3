"""Only run from test_mcud_ma_preset_rpc.sh, in its private hardware-free namespace."""

import json
import os
import pty
import select
import socket
import subprocess
import time
from pathlib import Path

PLAYER = b"02:00:00:00:00:42"
QUERY = b" status - 1 tags:alKd"
NEW = PLAYER + b" button c3_preset_2"
TOGGLE = PLAYER + b" button play_pause"
COLD = [PLAYER + b" power 1", PLAYER + b" button play"]
QEMU = [
    "/usr/bin/qemu-mipsel-static", "-B", "0x1000000000", "-R", "0x80000000",
    "-L", "/rt", "-E", "LD_LIBRARY_PATH=/rt/lib:/rt/usr/lib",
]
SERIAL = Path("/dev/ttyS0")
FIFO = Path("/tmp/mcu_cmd_fifo")
LEGACY = Path("/tmp/legacy-panel-preset")
UBUS = Path("/var/run/ubus/ubus.sock")


def collect(fd: int, duration: float) -> bytes:
    output = bytearray()
    end = time.monotonic() + duration
    while (left := end - time.monotonic()) > 0 and select.select([fd], [], [], left)[0]:
        chunk = os.read(fd, 4096)
        assert chunk, "fixture socket closed"
        output.extend(chunk)
    return bytes(output)


def wait_until(fn, timeout: float = 3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if result := fn():
            return result
        time.sleep(0.06)
    raise AssertionError("fixture prerequisite timed out")


def ubus(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*QEMU, "/rt/bin/ubus", "-s", str(UBUS), "-t", "1", *args],
        capture_output=True, timeout=2, check=False,
    )


def call(payload: dict, status: int, reply: dict | None = None):
    result = ubus("call", "mcud", "trigger_preset", json.dumps(payload))
    # Older ubus CLI returns the negative ubus status as an eight-bit exit code.
    assert result.returncode in (status, -status % 256), (
        payload, result.returncode, result.stdout, result.stderr,
    )
    if status == 0:
        assert json.loads(result.stdout) == reply, result.stdout
    else:
        assert not result.stdout.strip(), result.stdout
        expected = {2: b"Invalid argument", 4: b"Not found", 8: b"Not supported"}[status]
        assert expected.lower() in result.stderr.lower(), result.stderr


def preset(slot: int, status: int, reply: dict | None = None):
    call({"preset": slot}, status, reply)


def ma_commands(peer: socket.socket, expected: list[bytes]):
    lines = collect(peer.fileno(), 0.18).splitlines()
    actual = [
        line for line in lines
        if line != b"players 0 100" and QUERY not in line and b" mixer volume ?" not in line
    ]
    assert actual == expected, (actual, expected)


def confirm(master: int, wire: bytes):
    os.write(master, wire)
    collect(master, 0.18)


def no_legacy():
    assert not LEGACY.exists(), LEGACY.read_text()


def exercise(*, owned: bool, enabled: bool, standalone: bool):
    master, slave = pty.openpty()
    SERIAL.symlink_to(os.ttyname(slave))
    FIFO.unlink(missing_ok=True)
    LEGACY.unlink(missing_ok=True)
    env = dict(os.environ)
    env.pop("MCUD_MA_PANEL_PRESETS", None)
    env.pop("MCUD_STANDALONE_PRESET_RPC", None)
    if enabled:
        env["MCUD_MA_PANEL_PRESETS"] = "2"
    if standalone:
        env["MCUD_STANDALONE_PRESET_RPC"] = "1"

    try:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(4)
            args = ["-m", "-A", "127.0.0.1", "-Q", str(listener.getsockname()[1])]
            if owned:
                args.append("-o")
            with subprocess.Popen(
                [*QEMU, "/candidate", *args], env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ) as daemon:
                try:
                    peer, _ = listener.accept()
                    with peer:
                        wait_until(lambda: ubus("list", "mcud").stdout.strip() == b"mcud")
                        preset(0, 2)
                        preset(5, 2)
                        call({"preset": "2"}, 2)
                        if not owned and standalone:
                            preset(2, 0, {"preset": 2, "route": "standalone", "submitted": True})
                            wait_until(LEGACY.exists)
                            assert LEGACY.read_text() == "2\n"
                            ma_commands(peer, [])
                            return
                        if not owned or not enabled:
                            confirm(master, b"MCU+PLM+000\n")
                            preset(2, 8)
                            ma_commands(peer, [])
                            no_legacy()
                            return

                        # Confirmed source on this generation is mandatory, even with
                        # a known configured slot. A Wi-Fi placeholder does not count.
                        preset(2, 8)
                        confirm(master, b"MCU+M2S+011\nMCU+PLM+000\n")
                        preset(2, 4)
                        ma_commands(peer, [])
                        no_legacy()

                        peer.sendall(
                            b"players 0 100 count%3A1 playerid%3A"
                            + PLAYER.replace(b":", b"%3A")
                            + b" ip%3A127.0.0.1%3A2345\n"
                        )
                        assert QUERY in collect(peer.fileno(), 1.15)
                        peer.sendall(
                            PLAYER + QUERY + b" power%3A0 mode%3Astop mixer%20volume%3A25\n"
                        )
                        time.sleep(0.08)
                        # Denied slot cannot arm the next physical toggle.
                        preset(1, 8)
                        confirm(master, b"MCU+PLY+PUS\n")
                        ma_commands(peer, COLD)
                        preset(2, 0, {"preset": 2, "route": "music_assistant", "submitted": True})
                        ma_commands(peer, [NEW])
                        no_legacy()

                        confirm(master, b"MCU+PLY+PUS\n")
                        ma_commands(peer, [TOGGLE])
                        confirm(master, b"MCU+M2S+012\n")
                        preset(2, 8)
                        confirm(master, b"MCU+PLM+006\n")
                        preset(2, 8)
                        confirm(master, b"MCU+M2S+013\nMCU+PLM+005\n")
                        preset(2, 8)
                        ma_commands(peer, [])
                        no_legacy()

                        confirm(master, b"MCU+M2S+011\nMCU+PLM+000\n")
                        confirm(master, b"MCU+PLY+PUS\n")
                        ma_commands(peer, COLD)
                    time.sleep(0.2)
                    preset(2, 4)
                    no_legacy()
                finally:
                    daemon.terminate()
                    assert daemon.wait(timeout=2) == 0
    finally:
        SERIAL.unlink()
        os.close(slave)
        os.close(master)


if __name__ == "__main__":
    with subprocess.Popen(
        [*QEMU, "/rt/sbin/ubusd", "-s", str(UBUS)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as bus:
        try:
            wait_until(UBUS.is_socket)
            exercise(owned=True, enabled=True, standalone=True)
            exercise(owned=True, enabled=False, standalone=False)
            exercise(owned=False, enabled=True, standalone=False)
            exercise(owned=False, enabled=False, standalone=True)
        finally:
            bus.terminate()
            bus.wait(timeout=2)
    print("PASS actual ubus reply, MA-only wire, denied defaults/sources, and explicit standalone")
