"""Checks: each one measures something and returns a Result.

Every check is a small, synchronous, side-effect-free function of the host.
The monitor runs them in a thread pool and owns all alerting state.
"""

from __future__ import annotations

import shutil
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import IntEnum

import psutil


class Status(IntEnum):
    OK = 0
    WARNING = 1
    CRITICAL = 2

    @property
    def icon(self) -> str:
        return {Status.OK: "✅", Status.WARNING: "⚠️", Status.CRITICAL: "🔴"}[self]

    @property
    def label(self) -> str:
        return self.name.capitalize()


@dataclass(frozen=True)
class Result:
    status: Status
    summary: str
    value: float | None = None


@dataclass
class Check:
    """Base class. ``name`` must be unique; it is how users refer to a check."""

    name: str
    warning: float | None = None
    critical: float | None = None
    # How many consecutive bad results before an alert (rides out short spikes).
    confirm: int = 1

    kind: str = field(default="check", init=False)

    def run(self) -> Result:  # pragma: no cover - abstract
        raise NotImplementedError

    def grade(self, value: float, *, higher_is_worse: bool = True) -> Status:
        """Map a measurement to a status using the warning / critical limits."""

        def beyond(limit: float | None) -> bool:
            if limit is None:
                return False
            return value >= limit if higher_is_worse else value <= limit

        if beyond(self.critical):
            return Status.CRITICAL
        if beyond(self.warning):
            return Status.WARNING
        return Status.OK

    def describe(self) -> str:
        return self.kind


# ------------------------------------------------------------- system
@dataclass
class CpuCheck(Check):
    kind: str = field(default="cpu", init=False)

    def run(self) -> Result:
        value = psutil.cpu_percent(interval=1.0)
        return Result(self.grade(value), f"CPU {value:.0f}%", value)

    def describe(self) -> str:
        return f"CPU usage (warn {self.warning}%, crit {self.critical}%)"


@dataclass
class MemoryCheck(Check):
    kind: str = field(default="memory", init=False)

    def run(self) -> Result:
        mem = psutil.virtual_memory()
        used_gb = (mem.total - mem.available) / 1024**3
        total_gb = mem.total / 1024**3
        return Result(
            self.grade(mem.percent),
            f"Memory {mem.percent:.0f}% ({used_gb:.1f} / {total_gb:.1f} GB)",
            mem.percent,
        )

    def describe(self) -> str:
        return f"Memory usage (warn {self.warning}%, crit {self.critical}%)"


@dataclass
class DiskCheck(Check):
    path: str = "/"
    kind: str = field(default="disk", init=False)

    def run(self) -> Result:
        usage = shutil.disk_usage(self.path)
        percent = usage.used / usage.total * 100
        free_gb = usage.free / 1024**3
        return Result(
            self.grade(percent), f"Disk {self.path} {percent:.0f}% ({free_gb:.1f} GB free)", percent
        )

    def describe(self) -> str:
        return f"Disk {self.path} (warn {self.warning}%, crit {self.critical}%)"


@dataclass
class LoadCheck(Check):
    """1-minute load average divided by CPU count (1.0 = fully busy)."""

    kind: str = field(default="load", init=False)

    def run(self) -> Result:
        load1, _, _ = psutil.getloadavg()
        per_cpu = load1 / (psutil.cpu_count() or 1)
        return Result(self.grade(per_cpu), f"Load {load1:.2f} ({per_cpu:.2f} per CPU)", per_cpu)


# ------------------------------------------------------------- network
@dataclass
class HttpCheck(Check):
    """Fetch a URL. Warning/critical limits are response times in milliseconds."""

    url: str = ""
    expect_status: int = 200
    contains: str | None = None
    timeout: float = 10.0
    kind: str = field(default="http", init=False)

    def run(self) -> Result:
        request = urllib.request.Request(self.url, headers={"User-Agent": "vigil-monitor/0.1"})
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                status = response.status
                body = response.read(512_000) if self.contains else b""
        except urllib.error.HTTPError as error:
            status, body = error.code, b""
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            reason = getattr(error, "reason", error)
            return Result(Status.CRITICAL, f"{self.url} unreachable: {reason}")
        ms = (time.perf_counter() - started) * 1000
        if status != self.expect_status:
            return Result(
                Status.CRITICAL, f"{self.url} returned {status} (expected {self.expect_status})", ms
            )
        if self.contains and self.contains.encode() not in body:
            return Result(
                Status.CRITICAL, f"{self.url} is up but does not contain {self.contains!r}", ms
            )
        return Result(self.grade(ms), f"{self.url} {status} in {ms:.0f} ms", ms)

    def describe(self) -> str:
        return f"HTTP {self.url}"


@dataclass
class TlsCheck(Check):
    """Days until the TLS certificate expires. Limits are in days (lower is worse)."""

    host: str = ""
    port: int = 443
    timeout: float = 10.0
    kind: str = field(default="tls", init=False)

    def run(self) -> Result:
        context = ssl.create_default_context()
        try:
            with (
                socket.create_connection((self.host, self.port), timeout=self.timeout) as sock,
                context.wrap_socket(sock, server_hostname=self.host) as tls,
            ):
                cert = tls.getpeercert()
        except ssl.SSLCertVerificationError as error:
            return Result(
                Status.CRITICAL, f"{self.host}: certificate invalid ({error.verify_message})"
            )
        except OSError as error:
            return Result(
                Status.CRITICAL, f"{self.host}:{self.port} TLS connection failed: {error}"
            )
        expires = datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), UTC)
        days = (expires - datetime.now(UTC)).total_seconds() / 86400
        return Result(
            self.grade(days, higher_is_worse=False),
            f"{self.host} certificate expires in {days:.0f} days ({expires:%Y-%m-%d})",
            days,
        )

    def describe(self) -> str:
        return f"TLS certificate {self.host}"


@dataclass
class TcpCheck(Check):
    """A TCP port accepts connections (databases, SSH, mail, ...)."""

    host: str = "127.0.0.1"
    port: int = 0
    timeout: float = 5.0
    kind: str = field(default="tcp", init=False)

    def run(self) -> Result:
        started = time.perf_counter()
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout):
                pass
        except OSError as error:
            return Result(Status.CRITICAL, f"{self.host}:{self.port} closed ({error})")
        ms = (time.perf_counter() - started) * 1000
        return Result(self.grade(ms), f"{self.host}:{self.port} open ({ms:.0f} ms)", ms)

    def describe(self) -> str:
        return f"TCP {self.host}:{self.port}"


# ------------------------------------------------------------- services
@dataclass
class SystemdCheck(Check):
    unit: str = ""
    kind: str = field(default="systemd", init=False)

    def run(self) -> Result:
        try:
            result = subprocess.run(
                ["systemctl", "is-active", self.unit],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except FileNotFoundError:
            return Result(Status.CRITICAL, "systemctl not found (is this a systemd host?)")
        except subprocess.TimeoutExpired:
            return Result(Status.CRITICAL, f"systemctl is-active {self.unit} timed out")
        state = result.stdout.strip() or "unknown"
        status = Status.OK if state == "active" else Status.CRITICAL
        return Result(status, f"{self.unit} is {state}")

    def describe(self) -> str:
        return f"systemd unit {self.unit}"


@dataclass
class ProcessCheck(Check):
    """At least ``min_count`` processes whose name (or command line) matches."""

    process: str = ""
    min_count: int = 1
    kind: str = field(default="process", init=False)

    def run(self) -> Result:
        count = 0
        for proc in psutil.process_iter(["name", "cmdline"]):
            name = proc.info.get("name") or ""
            cmdline = " ".join(proc.info.get("cmdline") or [])
            if self.process == name or self.process in cmdline:
                count += 1
        status = Status.OK if count >= self.min_count else Status.CRITICAL
        return Result(status, f"{count} '{self.process}' process(es) running", count)

    def describe(self) -> str:
        return f"process {self.process}"


KINDS: dict[str, type[Check]] = {
    "cpu": CpuCheck,
    "memory": MemoryCheck,
    "disk": DiskCheck,
    "load": LoadCheck,
    "http": HttpCheck,
    "tls": TlsCheck,
    "tcp": TcpCheck,
    "systemd": SystemdCheck,
    "process": ProcessCheck,
}
