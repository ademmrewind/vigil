import http.server
import socket
import sys
import threading

import pytest

from vigil.checks import (
    DiskCheck,
    HttpCheck,
    MemoryCheck,
    ProcessCheck,
    Status,
    TcpCheck,
)
from vigil.config import EXAMPLE, ConfigError, build_check, parse


def test_grade_higher_and_lower_is_worse():
    check = DiskCheck(name="d", warning=80, critical=90)
    assert [check.grade(v) for v in (10, 80, 95)] == [Status.OK, Status.WARNING, Status.CRITICAL]
    days = DiskCheck(name="t", warning=21, critical=7)
    assert days.grade(30, higher_is_worse=False) is Status.OK
    assert days.grade(10, higher_is_worse=False) is Status.WARNING
    assert days.grade(3, higher_is_worse=False) is Status.CRITICAL


def test_disk_and_memory_checks_run(tmp_path):
    result = DiskCheck(name="disk", path=str(tmp_path), warning=101).run()
    assert result.status is Status.OK and 0 <= result.value <= 100
    assert "Memory" in MemoryCheck(name="mem").run().summary


def test_disk_thresholds_trigger(tmp_path):
    assert DiskCheck(name="disk", path=str(tmp_path), critical=0).run().status is Status.CRITICAL


def test_process_check_finds_python():
    exe = "python" if sys.platform != "win32" else "python.exe"
    assert ProcessCheck(name="p", process=exe).run().status is Status.OK or (
        ProcessCheck(name="p", process="python").run().status is Status.OK
    )
    assert ProcessCheck(name="p", process="no-such-process-xyz").run().status is Status.CRITICAL


def test_tcp_check_open_and_closed():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    try:
        assert TcpCheck(name="t", port=port).run().status is Status.OK
    finally:
        server.close()
    assert TcpCheck(name="t", port=port, timeout=1).run().status is Status.CRITICAL


@pytest.fixture
def web():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            code = 500 if self.path == "/broken" else 200
            self.send_response(code)
            self.end_headers()
            self.wfile.write(b"<h1>Welcome to the shop</h1>")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_http_check(web):
    assert HttpCheck(name="h", url=web + "/").run().status is Status.OK
    assert HttpCheck(name="h", url=web + "/", contains="Welcome").run().status is Status.OK
    missing = HttpCheck(name="h", url=web + "/", contains="Checkout").run()
    assert missing.status is Status.CRITICAL and "does not contain" in missing.summary
    broken = HttpCheck(name="h", url=web + "/broken").run()
    assert broken.status is Status.CRITICAL and "500" in broken.summary
    slow = HttpCheck(name="h", url=web + "/", warning=0).run()
    assert slow.status is Status.WARNING


def test_http_check_unreachable():
    result = HttpCheck(name="h", url="http://127.0.0.1:9/", timeout=2).run()
    assert result.status is Status.CRITICAL and "unreachable" in result.summary


def test_example_config_parses():
    import tomllib

    config = parse(tomllib.loads(EXAMPLE), env={"VIGIL_TELEGRAM_TOKEN": "t"})
    assert config.telegram and config.telegram.chat_ids == [123456789]
    assert [c.kind for c in config.checks] == [
        "cpu", "memory", "disk", "load", "http", "tls", "tcp", "systemd",
    ]  # fmt: skip
    assert config.checks[0].confirm == 3
    assert config.daily_report == "09:00"
    names = [c.name for c in config.checks]
    assert "website" in names and "disk /" in names and "postgres" in names


def test_config_errors():
    base = {"telegram": {"chat_ids": [1]}, "check": [{"type": "cpu"}]}
    with pytest.raises(ConfigError, match="VIGIL_TELEGRAM_TOKEN"):
        parse(base, env={})
    with pytest.raises(ConfigError, match="chat_ids"):
        parse({**base, "telegram": {}}, env={"VIGIL_TELEGRAM_TOKEN": "t"})
    with pytest.raises(ConfigError, match="no \\[\\[check\\]\\]"):
        parse({**base, "check": []}, env={"VIGIL_TELEGRAM_TOKEN": "t"})
    with pytest.raises(ConfigError, match="duplicate"):
        parse(
            {**base, "check": [{"type": "cpu"}, {"type": "cpu"}]}, env={"VIGIL_TELEGRAM_TOKEN": "t"}
        )
    with pytest.raises(ConfigError, match="HH:MM"):
        parse({**base, "monitor": {"daily_report": "9am"}}, env={"VIGIL_TELEGRAM_TOKEN": "t"})
    # Without Telegram (for `vigil check`) the section is optional.
    assert parse({"check": [{"type": "cpu"}]}, need_telegram=False).telegram is None


def test_build_check_validation():
    with pytest.raises(ConfigError, match="type must be"):
        build_check({"type": "ping"})
    with pytest.raises(ConfigError, match="unknown option"):
        build_check({"type": "cpu", "treshold": 3})
    with pytest.raises(ConfigError, match="needs 'url'"):
        build_check({"type": "http"})
    assert build_check({"type": "tcp", "port": 22}).name == "tcp 127.0.0.1:22"
