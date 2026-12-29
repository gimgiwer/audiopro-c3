"""QEMU/PTTY test; only run in the namespace set up by test_mcud_ma_panel_wire.sh."""

import json
import os
import pty
import select
import socket
import subprocess
import time
from pathlib import Path

PLAYER = b"02:00:00:00:00:42"
QEMU = [
    "/usr/bin/qemu-mipsel-static",
    "-B",
    "0x1000000000",
    "-R",
    "0x80000000",
    "-L",
    "/rt",
    "-E",
    "LD_LIBRARY_PATH=/rt/lib:/rt/usr/lib",
    "/candidate",
]
SERIAL = Path("/dev/ttyS0")
LEGACY = Path("/tmp/legacy-panel-preset")
FIFO = Path("/tmp/mcu_cmd_fifo")


def collect(fd: int, duration: float) -> bytes:
    until = time.monotonic() + duration
    output = bytearray()
    while (left := until - time.monotonic()) > 0 and select.select([fd], [], [], left)[
        0
    ]:
        chunk = os.read(fd, 4096)
        assert chunk, "stream closed early"
        output.extend(chunk)
    return bytes(output)


def wait_for(fd: int, expected: bytes, duration: float = 2.0) -> None:
    result = collect(fd, duration)
    assert expected in result, (expected, result)


def exercise(*, enabled: bool, owns_ma: bool) -> dict[str, list[str]]:
    saved = Path("/etc/mcud.volume")
    live = Path("/tmp/mcud.volume")
    handoff = owns_ma and not enabled
    marker = Path("/tmp/mcud-ma-volume-handoff")
    if handoff:
        marker.touch()
        live.write_text("25\n")
    else:
        live.unlink(missing_ok=True)
    saved.write_text("25\n" if handoff else "100\n" if owns_ma else "50\n")
    master, slave = pty.openpty()
    SERIAL.symlink_to(os.ttyname(slave))
    FIFO.unlink(missing_ok=True)
    LEGACY.unlink(missing_ok=True)
    env = dict(os.environ)
    env.pop("MCUD_MA_PANEL_PRESETS", None)
    if enabled:
        env["MCUD_MA_PANEL_PRESETS"] = "2"
    evidence = {}
    try:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(4)
            args = ["-m", "-A", "127.0.0.1", "-Q", str(listener.getsockname()[1])]
            if owns_ma:
                args.append("-o")
            with subprocess.Popen(
                [*QEMU, *args],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as daemon:
                try:
                    peer, _ = listener.accept()
                    with peer:
                        if handoff:
                            startup = collect(master, 0.1)
                            assert b"AXX+BOT+DON\n" not in startup, startup
                            assert b"AXX+POW+000\n" not in startup, startup
                            assert b"AXX+MCU+VER\n" in startup, startup

                        def press(
                            frame: bytes,
                            uart_reply: bytes | None,
                            commands: list[bytes],
                            legacy: list[str],
                            test: str,
                        ) -> None:
                            os.write(master, frame)
                            if uart_reply:
                                wait_for(master, uart_reply, 0.19)
                            else:
                                collect(master, 0.19)
                            lines = collect(peer.fileno(), 0.18).splitlines()
                            actual = [
                                line
                                for line in lines
                                if line != b"players 0 100"
                                and not any(
                                    suffix in line
                                    for suffix in (
                                        b" status - 1 tags:alKd",
                                        b" mixer volume ?",
                                    )
                                )
                            ]
                            assert actual == commands, (frame, actual, commands)
                            recorded = (
                                LEGACY.read_text().splitlines()
                                if LEGACY.exists()
                                else []
                            )
                            assert recorded == legacy, (frame, recorded, legacy)
                            evidence[test] = [line.decode() for line in actual]
                            LEGACY.unlink(missing_ok=True)

                        wait_for(peer.fileno(), b"players 0 100\n", 0.19)
                        if enabled and owns_ma:
                            os.write(master, b"MCU+BAT++ON\n")
                            os.write(master, b"MCU+M2S+011\nMCU+PLM+000\n")
                            press(
                                b"MCU+KEY+002\n", b"AXX+KEY+RDY\n", [], [], "unresolved"
                            )
                            # Invalidate confirmation while leaving the Wi-Fi placeholder.
                            os.write(master, b"MCU+PLM+999\n")
                        peer.sendall(
                            b"players 0 100 count%3A1 playerid%3A"
                            + PLAYER.replace(b":", b"%3A")
                            + b" ip%3A127.0.0.1%3A2345\n"
                        )
                        wait_for(peer.fileno(), b"status - 1 tags:alKd\n", 1.15)
                        stopped = PLAYER + b" status - 1 tags:alKd power%3A0 mode%3Astop "
                        if handoff:
                            peer.sendall(stopped + b"mixer%20volume%3A19\n")
                            wait_for(peer.fileno(), PLAYER + b" mixer volume 25\n", 0.3)
                            assert marker.is_file()
                        peer.sendall(stopped + b"mixer%20volume%3A25\n")
                        cold = [PLAYER + b" power 1", PLAYER + b" button play"]
                        toggle = [PLAYER + b" button play_pause"]
                        if enabled and owns_ma:
                            press(
                                b"MCU+KEY+002\n",
                                b"AXX+KEY+RDY\n",
                                [],
                                [],
                                "unconfirmed_start",
                            )
                            os.write(master, b"MCU+PLM+000\n")
                            press(
                                b"MCU+PLY+PUS\n", None, cold, [], "cold_before_preset"
                            )
                            press(
                                b"MCU+KEY+002\n",
                                b"AXX+KEY+RDY\n",
                                [PLAYER + b" button c3_preset_2"],
                                [],
                                "native",
                            )
                            # Keep the last LMS mode stop/power 0 even after
                            # the successful socket write. Only the gesture is
                            # sent; the firmware cannot claim a preset played.
                            press(
                                b"MCU+PLY+PUS\n",
                                None,
                                toggle,
                                [],
                                "recent_preset_toggle",
                            )
                            press(
                                b"MCU+PLY+PUS\n",
                                None,
                                toggle,
                                [],
                                "recent_second_toggle",
                            )
                            time.sleep(2.05)
                            press(
                                b"MCU+PLY+PUS\n",
                                None,
                                cold,
                                [],
                                "expired_preset_toggle",
                            )

                            press(
                                b"MCU+KEY+002\n",
                                b"AXX+KEY+RDY\n",
                                [PLAYER + b" button c3_preset_2"],
                                [],
                                "preset_before_source_change",
                            )
                            os.write(
                                master,
                                b"MCU+M2S+012\nMCU+PLM+006\nMCU+M2S+011\nMCU+PLM+000\n",
                            )
                            press(
                                b"MCU+PLY+PUS\n", None, cold, [], "source_change_cold"
                            )

                            peer.sendall(
                                PLAYER
                                + b" status - 1 tags:alKd power%3A1 mode%3Apause "
                                b"mixer%20volume%3A25\n"
                            )
                            time.sleep(0.06)
                            press(
                                b"MCU+PLY+PUS\n",
                                None,
                                toggle,
                                [],
                                "ordinary_paused_toggle",
                            )
                            press(
                                b"MCU+KEY+001\n",
                                b"AXX+KEY+RDY\n",
                                [],
                                ["1"],
                                "other_slot",
                            )
                            press(b"MCU+PRE+002\n", b"AXX+PRE+FF2\n", [], [], "hold")
                            os.write(master, b"MCU+M2S+012\n")
                            press(
                                b"MCU+KEY+002\n",
                                b"AXX+KEY+RDY\n",
                                [],
                                [],
                                "unconfirmed_switch",
                            )
                            os.write(master, b"MCU+PLM+006\n")
                            time.sleep(0.10)
                            press(
                                b"MCU+KEY+002\n",
                                b"AXX+KEY+RDY\n",
                                [],
                                ["2"],
                                "bluetooth",
                            )
                            press(b"MCU+PLY+PUS\n", None, [], [], "bluetooth_play")
                            os.write(master, b"MCU+M2S+013\nMCU+PLM+005\n")
                            time.sleep(0.10)
                            press(b"MCU+KEY+002\n", b"AXX+KEY+RDY\n", [], ["2"], "aux")
                            press(b"MCU+PLY+PUS\n", None, [], [], "aux_play")
                        else:
                            press(
                                b"MCU+KEY+002\n",
                                b"AXX+KEY+RDY\n",
                                [],
                                ["2"],
                                "not_owned" if enabled else "default",
                            )
                            if owns_ma:
                                press(b"MCU+PLY+PUS\n", None, cold, [], "default_cold")
                                press(
                                    b"MCU+KEY+VOL+\n",
                                    None,
                                    [PLAYER + b" mixer volume +5"],
                                    [],
                                    "ma_level",
                                )
                            else:
                                press(b"MCU+KEY+VOL+\n", None, [], [], "local_level")
                        if handoff:
                            # The isolated runtime has no ALSA device.
                            peer.sendall(
                                PLAYER
                                + b" status - 1 tags:alKd power%3A1 mode%3Aplay "
                                b"mixer%20volume%3A25 current_title%3Aprobe\n"
                            )
                            time.sleep(0.1)
                            meta = json.loads(Path("/tmp/audiopro_meta.json").read_text())
                            assert meta["playing"] is True
                            assert b"AXX+PLY+001" not in collect(master, 0.05)
                            os.write(master, b"MCU+PLY+GET\n")
                            wait_for(master, b"AXX+PLY+000\n", 0.2)

                finally:
                    daemon.terminate()
                    assert daemon.wait(timeout=2) == 0
    finally:
        SERIAL.unlink()
        os.close(slave)
        os.close(master)
    if enabled and owns_ma:
        assert Path("/tmp/mcud-charging").read_text().strip() == "1"
    assert not marker.exists()
    expected_volume = "25" if owns_ma else "55"
    assert saved.read_text().strip() == expected_volume
    assert Path("/tmp/mcud.volume").read_text().strip() == expected_volume
    return evidence


if __name__ == "__main__":
    print(
        json.dumps(
            {
                **exercise(enabled=True, owns_ma=True),
                **exercise(enabled=False, owns_ma=True),
                **exercise(enabled=True, owns_ma=False),
            },
            sort_keys=True,
        )
    )
