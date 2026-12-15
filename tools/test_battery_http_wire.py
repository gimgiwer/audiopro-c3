"""Private QEMU/openwrt wire fixture; invoked only by test_battery_http_wire.sh."""

import contextlib
import http.client
import json
import os
import pty
import select
import socket
import ssl
import subprocess
import tempfile
import time
from pathlib import Path

QEMU = [
    "/usr/bin/qemu-mipsel-static",
    "-L",
    "/ow",
    "-E",
    "LD_LIBRARY_PATH=/ow/lib:/ow/usr/lib:/deps/lib:/deps/usr/lib",
    "-E",
    "LUA_CPATH=/ow/usr/lib/lua/?.so",
]
HOST, PEER = "127.0.0.10", "127.0.0.20"
SECRET = "7a" * 32  # nonsecret fixture value
AUTH = "C3Battery " + SECRET
ROUTE = "/api/battery"
READER = Path("/etc/c3-battery/reader")
CERT = "/tls/test.crt"
EMPTY = {
    "percent": None,
    "external_power": None,
    "sample_age_s": None,
    "mcu_low": False,
}


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def wait_until(check):
    end = time.monotonic() + 2.5
    while not check():
        require(time.monotonic() < end, "fixture did not become ready")
        time.sleep(0.02)


def free_port():
    with socket.socket() as reserve:
        reserve.bind(("0.0.0.0", 0))
        return reserve.getsockname()[1]


def poll_port(port):
    try:
        with socket.create_connection((HOST, port), timeout=0.1):
            return True
    except OSError:
        return False


@contextlib.contextmanager
def process(command, env=None):
    with tempfile.TemporaryFile() as logs:
        child = subprocess.Popen(
            [*QEMU, *command], env=env, stdout=logs, stderr=subprocess.STDOUT
        )
        try:
            yield child
        except BaseException:
            logs.seek(0)
            print(logs.read().decode(errors="replace")[-3500:])
            raise
        finally:
            child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def call(
    port, tls, *, host=HOST, peer=PEER, path=ROUTE, method="GET", auth=AUTH, extra=None
):
    headers = {} if auth is None else {"Authorization": auth}
    if extra:
        headers.update(extra)
    options = {"source_address": (peer, 0), "timeout": 3}
    if tls:
        conn = http.client.HTTPSConnection(host, port, context=tls, **options)
    else:
        conn = http.client.HTTPConnection(host, port, **options)
    try:
        conn.request(method, path, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        require(SECRET.encode() not in body, "response contained auth")
        require(SECRET not in resp.getheader("Location", ""), "redirect contained auth")
        return resp.status, resp.getheader("Cache-Control"), body
    finally:
        conn.close()


def expect(status, *args, **kwargs):
    seen, cache, body = call(*args, **kwargs)
    require(seen == status, (seen, body))
    if status in (200, 503):
        require(cache == "no-store", cache)
        return json.loads(body)
    return None


def main():
    require(socket.if_nameindex() == [(1, "lo")], "host network is not isolated")
    Path("/etc/config").mkdir()
    Path("/etc/config/mcud").write_text(
        "config mcud 'main'\n option auth_enabled '1'\n"
    )
    READER.parent.mkdir(mode=0o700)
    serial = Path("/dev/ttyS0")
    master, slave = pty.openpty()
    serial.symlink_to(os.ttyname(slave))
    sock = Path("/var/run/ubus/ubus.sock")
    try:
        with process(["/ow/sbin/ubusd", "-s", str(sock)]):
            wait_until(sock.exists)
            with process(
                ["/candidate", "-m", "-k", "0"],
                env={**os.environ, "MCUD_BATTERY_TELEMETRY": "1"},
            ):
                # Empty out the initial UART writes before beginning HTTP requests.
                wait_until(lambda: bool(select.select([master], [], [], 0)[0]))
                boot = b""
                end = time.monotonic() + 2.0
                while b"AXX+BAT+GET" not in boot:
                    require(time.monotonic() < end, boot)
                    if select.select([master], [], [], 0.1)[0]:
                        boot += os.read(master, 4096)
                https, http = free_port(), free_port()
                command = [
                    "/ow/usr/sbin/uhttpd",
                    "-f",
                    "-s",
                    f"0.0.0.0:{https}",
                    "-p",
                    f"0.0.0.0:{http}",
                    "-C",
                    CERT,
                    "-K",
                    "/tls/test.key",
                    "-h",
                    "/www",
                    "-l",
                    "/api",
                    "-L",
                    "/www/api.lua",
                    "-t",
                    "4",
                    "-T",
                    "4",
                ]
                trusted = ssl.create_default_context(cafile=CERT)
                with process(command):
                    wait_until(lambda: poll_port(https))
                    expect(404, https, trusted)  # opt-in absent
                    READER.write_text(f"peer={PEER}\nlistener={HOST}\ntoken={SECRET}\n")
                    READER.chmod(0o600)
                    require(
                        expect(200, https, trusted) == EMPTY,
                        "startup does not know battery",
                    )
                    try:
                        call(https, ssl.create_default_context())
                    except ssl.SSLCertVerificationError:
                        pass
                    else:
                        raise AssertionError("untrusted CA was accepted")
                    expect(404, http, None)
                    expect(
                        404,
                        https,
                        trusted,
                        peer="127.0.0.21",
                        extra={"X-Forwarded-For": PEER},
                    )
                    expect(404, https, trusted, host="127.0.0.11")
                    expect(404, https, trusted, auth="C3Battery " + ("8a" * 32))
                    expect(404, https, trusted, auth="Bearer " + SECRET)
                    expect(404, https, trusted, auth=None)
                    expect(404, https, trusted, method="HEAD")
                    expect(404, https, trusted, method="POST")
                    expect(404, https, trusted, path="/api/battery?")
                    expect(404, https, trusted, path="/api/battery?mode=x")
                    expect(403, https, trusted, path="/api?action=save_security")
                    expect(404, https, trusted, path="/etc/c3-battery/reader")
                    os.write(master, b"MCU+BAT+OFF\nMCU+BAT+014\nMCU+BAT+LOW\n")

                    def battery_low():
                        payload = expect(200, https, trusted)
                        return payload["percent"] == 14 and payload["mcu_low"] is True

                    wait_until(battery_low)
                    require(
                        not select.select([master], [], [], 0.1)[0],
                        "HTTP queries wrote UART",
                    )
                # The existing global redirect may run before Lua. The dedicated
                # header is never a query parameter and must not enter Location.
                with process([*command, "-q"]):
                    wait_until(lambda: poll_port(http))
                    code, _, _ = call(http, None)
                    require(code in (301, 302, 307, 308), code)
        print(
            "PASS: verified TLS through actual MIPS uhttpd/Lua and local mcud, no admin or UART writes"
        )
    finally:
        serial.unlink()
        os.close(master)
        os.close(slave)


if __name__ == "__main__":
    main()
