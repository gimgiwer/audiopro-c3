"""Run inside test_mcud_parity.sh's isolated loopback and device namespace."""

import json
import os
import pty
import re
import select
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import cast

GUEST_BASE = 0x1000000000
GUEST_LIMIT = GUEST_BASE + 0x80000000
QEMU = [
    "/usr/bin/qemu-mipsel-static",
    "-B",
    hex(GUEST_BASE),
    "-R",
    hex(GUEST_LIMIT - GUEST_BASE),
    "-L",
    "/rt",
    "-E",
    "LD_LIBRARY_PATH=/rt/lib:/rt/usr/lib",
]
RPC = {
    "status": {},
    "set_volume": {"volume": "Integer"},
    "set_source": {"source": "String"},
    "set_mute": {"mute": "Integer"},
    "set_network_state": {"state": "String", "link": "String", "error": "String"},
    "set_power_policy": {
        field: "Integer"
        for field in (
            "keepalive_sec",
            "auto_sleep_min",
            "sleep_on_no_network",
            "no_network_timeout_min",
            "sleep_in_aux",
            "sleep_in_bt",
        )
    },
    "trigger_preset": {"preset": "Integer"},
    "transport": {"cmd": "String"},
    "poweroff": {},
}
UBUS_SOCKET = Path("/var/run/ubus/ubus.sock")
CMD_FIFO = Path("/tmp/mcu_cmd_fifo")
PLAYER = b"02:22:33:44:55:66"


def check(ok: bool, message: object) -> None:
    if not ok:
        raise AssertionError(message)


def ubus(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*QEMU, "/rt/bin/ubus", "-t", "1", *args],
        capture_output=True,
        text=True,
        timeout=2,
        check=False,
    )


def call(name: str, payload: str = "{}") -> dict[str, object]:
    result = ubus("call", "mcud", name, payload)
    check(result.returncode == 0, (name, result.stderr))
    return cast("dict[str, object]", json.loads(result.stdout or "{}"))


def resource_stats(pid: int) -> dict[str, int]:
    fields = ("VmRSS", "RssAnon", "VmHWM", "Threads")
    lines = Path(f"/proc/{pid}/status").read_text().splitlines()
    result = {}
    for line in lines:
        k, _, values = line.partition(":")
        if k in fields:
            result[k] = int(values.split()[0])
    check(set(result) == set(fields), result)
    guest = False
    result.update(GuestRss=0, GuestPss=0, GuestAnon=0)
    for line in Path(f"/proc/{pid}/smaps").read_text().splitlines():
        if match := re.match(r"^([0-9a-f]+)-([0-9a-f]+)", line):
            start, end = (int(value, 16) for value in match.groups())
            guest = GUEST_BASE <= start < end <= GUEST_LIMIT
        if guest:
            name, _, values = line.partition(":")
            renamed = {"Rss": "GuestRss", "Pss": "GuestPss", "Anonymous": "GuestAnon"}
            if name in renamed:
                result[renamed[name]] += int(values.split()[0])
    check(result["GuestRss"] > 0, "QEMU guest pages not mapped in the requested range")
    return result


def read_for(fd: int, duration: float) -> bytes:
    stop = time.monotonic() + duration
    output = bytearray()
    while select.select([fd], [], [], max(0, stop - time.monotonic()))[0]:
        chunk = os.read(fd, 4096)
        check(bool(chunk), "connection closed")
        output.extend(chunk)
        if time.monotonic() >= stop:
            break
    return bytes(output)


def wait_for_file(path: Path) -> None:
    stop = time.monotonic() + 2.0
    while not path.exists():
        check(time.monotonic() < stop, f"{path} missing")
        time.sleep(0.02)


def start_broker() -> tuple[subprocess.Popen[bytes], int]:
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    config = Path("/tmp/mosquitto.conf")
    config.write_text(
        f"user root\nlistener {port} 127.0.0.1\nallow_anonymous true\npersistence false\n"
    )
    broker = subprocess.Popen(
        ["/usr/bin/mosquitto", "-c", str(config)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    stop = time.monotonic() + 2.0
    try:
        while time.monotonic() < stop:
            check(broker.poll() is None, "broker exited")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                    return broker, port
            except OSError:
                time.sleep(0.02)
        raise TimeoutError("broker did not listen")
    except Exception:
        broker.terminate()
        broker.wait(timeout=2)
        raise


def mqtt(action: str, port: int, *args: str) -> str:
    result = subprocess.run(
        [f"/usr/bin/mosquitto_{action}", "-h", "127.0.0.1", "-p", str(port), *args],
        capture_output=True,
        text=True,
        timeout=4,
        check=False,
    )
    check(result.returncode == 0, (f"MQTT {action}", result.stderr))
    return result.stdout.strip()


def exercise(
    bin_path: str, *, safe_mute: bool
) -> tuple[dict[str, str], list[dict[str, int]]]:
    serial = Path("/dev/ttyS0")
    master, slave = pty.openpty()
    serial.symlink_to(os.ttyname(slave))
    CMD_FIFO.unlink(missing_ok=True)
    broker, mqtt_port = start_broker()
    with socket.socket() as listener, tempfile.TemporaryFile() as logs:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(4.0)
        child = subprocess.Popen(
            [
                *QEMU,
                bin_path,
                "-h",
                "127.0.0.1",
                "-p",
                str(mqtt_port),
                "-A",
                "127.0.0.1",
                "-Q",
                str(listener.getsockname()[1]),
                "-o",
                "-l",
                "3",
                "-v",
                "25",
            ],
            stdout=logs,
            stderr=subprocess.STDOUT,
        )
        try:
            return run_panel(child, listener, master, mqtt_port, safe_mute=safe_mute)
        except Exception:
            logs.seek(0)
            print(logs.read().decode(errors="replace")[-4000:])
            raise
        finally:
            child.send_signal(signal.SIGTERM)
            try:
                code = child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise
            finally:
                broker.terminate()
                broker.wait(timeout=2)
                serial.unlink()
                os.close(master)
                os.close(slave)
            check(code == 0, (bin_path, "did not shut down cleanly", code))


def run_panel(
    child: subprocess.Popen[bytes],
    listener: socket.socket,
    master: int,
    mqtt_port: int,
    *,
    safe_mute: bool,
) -> tuple[dict[str, str], list[dict[str, int]]]:
    c, _ = listener.accept()
    with c:
        check(read_for(c.fileno(), 0.10) == b"players 0 100\n", "player discovery")
        boot = read_for(master, 0.04).splitlines()
        required = [
            b"AXX+MCU+RDY",
            b"AXX+POW+000",
            b"AXX+BOT+DON",
            b"AXX+M2S+007",
            b"AXX+M2S+011",
            b"AXX+MUT+001" if safe_mute else b"AXX+MUT+000",
            b"AXX+MCU+VER",
            b"AXX+BAT+GET",
        ]
        check([line for line in boot if line in required] == required, boot)
        wait_for_file(CMD_FIFO)
        availability = mqtt(
            "sub", mqtt_port, "-t", "audiopro_c3/status", "-C", "1", "-W", "3"
        )
        check(availability == "online", ("MQTT retained availability", availability))
        idle = resource_stats(child.pid)

        signatures = ubus("-v", "list", "mcud")
        methods = {
            name: json.loads(policy)
            for name, policy in re.findall(
                r'^\s+"([^"]+)":(\{.*\})\s*$', signatures.stdout, re.MULTILINE
            )
        }
        check(methods == RPC, (methods, signatures.stderr))
        init = call("status")
        check(init["source"] == "wifi" and init["volume"] == 25, init)
        c.sendall(
            b"players 0 100 count%3A1 playerid%3A02%3A22%3A33%3A44%3A55%3A66"
            b" ip%3A127.0.0.1%3A2345\n"
        )
        queries = read_for(c.fileno(), 1.3).splitlines()
        check(PLAYER + b" status - 1 tags:alKd" in queries, queries)
        c.sendall(
            PLAYER
            + b" status - 1 tags:alKd power%3A1 mode%3Aplay mixer%20volume%3A20\n"
        )
        time.sleep(0.08)
        playing = call("status")
        check(playing["volume"] == 20, playing)

        def expect(frames: list[bytes], commands: list[bytes]) -> None:
            for frame in frames:
                os.write(master, frame)
                time.sleep(0.018)
            assert_commands(commands)

        def assert_commands(commands: list[bytes]) -> None:
            reply = read_for(c.fileno(), 0.16).splitlines()
            ignored = (b" status - 1 tags:alKd", b" mixer volume ?")
            got = [
                line
                for line in reply
                if line != b"players 0 100" and not any(t in line for t in ignored)
            ]
            check(got == [PLAYER + b" " + cmd for cmd in commands], got)

        expect(
            [b"MCU+KEY+001\nM", b"CU+PLY+PUS\nMCU+KEY+PLPA\n"],
            [b"button play_pause"],
        )
        expect([b"MCU+PLY+PRVMCU+PLY+NXT&"], [b"button rew", b"button fwd"])
        expect([b"MCU+M2S+012\n"], [b"button pause"])
        check(call("status")["source"] == "bluetooth", "BT source")
        expect([b"MCU+PLY+PUS\n"], [])
        expect([b"MCU+PLM+005\n"], [])
        check(call("status")["source"] == "aux", "AUX source")
        expect([b"MCU+PLM+000\nMCU+PLY+PUS\n"], [b"button play_pause"])
        check(call("status")["source"] == "wifi", "Wi-Fi source")
        call("transport", '{"cmd":"pause"}')
        assert_commands([b"button pause"])
        mqtt("pub", mqtt_port, "-t", "audiopro_c3/player/command", "-m", "PAUSE")
        assert_commands([b"button pause"])
        refused = ubus("call", "mcud", "set_source", '{"source":"bt"}')
        check(refused.returncode == 248, (refused.returncode, refused.stderr))
        fifo = os.open(CMD_FIFO, os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.write(fifo, b"MCU+VOL+GET\n")
        finally:
            os.close(fifo)
        check(b"AXX+VOL+020" in read_for(master, 0.10).splitlines(), "FIFO volume")
        active = resource_stats(child.pid)
        schema = {key: type(value).__name__ for key, value in init.items()}
        return schema, [idle, active]


def main() -> None:
    check(socket.if_nameindex() == [(1, "lo")], "test requires private loopback")
    Path("/etc/passwd").write_text("root:x:0:0:root:/root:/bin/sh\n")
    Path("/etc/group").write_text("root:x:0:\n")
    daemon = subprocess.Popen([*QEMU, "/rt/sbin/ubusd", "-s", str(UBUS_SOCKET)])
    try:
        wait_for_file(UBUS_SOCKET)
        old_schema, old = exercise("/baseline", safe_mute=False)
        new_schema, new = exercise(
            "/candidate", safe_mute=os.getenv("MCUD_CANDIDATE_C") != "1"
        )
        check(new_schema == old_schema, (old_schema, new_schema))
        for state, ref, trial in zip(("idle", "active + IPC"), old, new, strict=True):
            print(f"{state}: qemu+guest baseline={ref} candidate={trial}")
            # The fixed QEMU arena excludes the JIT and host allocator from this gate.
            check(
                trial["GuestRss"] <= ref["GuestRss"] + 2048,
                "guest RSS grew > 2 MiB",
            )
            check(trial["Threads"] <= ref["Threads"], "candidate added worker threads")
        print("boot + UART -> TCP CLI + source switching + ubus + MQTT + FIFO passed")
    finally:
        daemon.terminate()
        daemon.wait(timeout=2)


if __name__ == "__main__":
    main()
