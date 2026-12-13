"""Configuration file (TOML).

See ``vigil init`` or examples/vigil.toml for a commented example.
The Telegram bot token is read from an environment variable, never from the
config file, so the config can be committed or shared safely.
"""

from __future__ import annotations

import os
import socket
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from .checks import KINDS, Check


class ConfigError(ValueError):
    pass


@dataclass
class TelegramConfig:
    token: str
    chat_ids: list[int]


@dataclass
class Config:
    telegram: TelegramConfig | None
    checks: list[Check]
    interval: float = 60.0
    reminder: float = 3600.0
    daily_report: str | None = "09:00"
    hostname: str = field(default_factory=socket.gethostname)


def _default_name(kind: str, raw: dict[str, Any]) -> str:
    target = (
        raw.get("path")
        or raw.get("url")
        or raw.get("host")
        or raw.get("unit")
        or raw.get("process")
    )
    if kind == "tcp" and raw.get("port"):
        target = f"{raw.get('host', '127.0.0.1')}:{raw['port']}"
    return f"{kind} {target}" if target else kind


def build_check(raw: dict[str, Any]) -> Check:
    raw = dict(raw)
    kind = raw.pop("type", None)
    if kind not in KINDS:
        raise ConfigError(f"check type must be one of {', '.join(KINDS)}; got {kind!r}")
    cls = KINDS[kind]
    allowed = {f.name for f in fields(cls) if f.init}
    unknown = set(raw) - allowed
    if unknown:
        raise ConfigError(
            f"{kind} check: unknown option(s) {', '.join(sorted(unknown))}; "
            f"allowed: {', '.join(sorted(allowed))}"
        )
    raw.setdefault("name", _default_name(kind, raw))
    required = {
        "http": "url",
        "tls": "host",
        "tcp": "port",
        "systemd": "unit",
        "process": "process",
    }
    if kind in required and not raw.get(required[kind]):
        raise ConfigError(f"{kind} check {raw['name']!r} needs {required[kind]!r}")
    try:
        return cls(**raw)
    except TypeError as error:
        raise ConfigError(f"{kind} check: {error}") from None


def _parse_time(value: str) -> str:
    try:
        hour, minute = (int(part) for part in value.split(":"))
    except ValueError:
        raise ConfigError(f"daily_report must look like HH:MM, got {value!r}") from None
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ConfigError(f"daily_report out of range: {value!r}")
    return f"{hour:02d}:{minute:02d}"


def parse(
    data: dict[str, Any], *, env: dict[str, str] | None = None, need_telegram: bool = True
) -> Config:
    env = os.environ if env is None else env
    monitor = data.get("monitor", {})

    telegram = None
    tg = data.get("telegram")
    if tg is not None:
        token_env = tg.get("token_env", "VIGIL_TELEGRAM_TOKEN")
        token = env.get(token_env, "")
        chat_ids = [int(c) for c in tg.get("chat_ids", [])]
        if need_telegram and not token:
            raise ConfigError(f"set the bot token in the {token_env} environment variable")
        if need_telegram and not chat_ids:
            raise ConfigError("telegram.chat_ids is empty; send /id to your bot to find yours")
        telegram = TelegramConfig(token=token, chat_ids=chat_ids)
    elif need_telegram:
        raise ConfigError("missing [telegram] section")

    raw_checks = data.get("check", [])
    if not raw_checks:
        raise ConfigError("no [[check]] entries configured")
    checks = [build_check(c) for c in raw_checks]
    names = [c.name for c in checks]
    duplicates = {n for n in names if names.count(n) > 1}
    if duplicates:
        raise ConfigError(
            f"duplicate check names: {', '.join(sorted(duplicates))}; set name = '...'"
        )

    report = monitor.get("daily_report", "09:00")
    interval = float(monitor.get("interval", 60))
    if interval < 5:
        raise ConfigError("monitor.interval must be at least 5 seconds")
    return Config(
        telegram=telegram,
        checks=checks,
        interval=interval,
        reminder=float(monitor.get("reminder", 3600)),
        daily_report=_parse_time(report) if report else None,
        hostname=monitor.get("hostname") or socket.gethostname(),
    )


def load(path: str | Path, **kwargs: Any) -> Config:
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path} (create one with `vigil init`)") from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from None
    return parse(data, **kwargs)


EXAMPLE = """\
# vigil configuration. Docs: https://github.com/ademmrewind/vigil
#
# The bot token is NOT stored here. Put it in an environment variable:
#   export VIGIL_TELEGRAM_TOKEN="<token from @BotFather>"

[telegram]
token_env = "VIGIL_TELEGRAM_TOKEN"
# Who may talk to the bot and receive alerts. Send /id to the bot to find yours.
chat_ids = [123456789]

[monitor]
interval = 60           # seconds between check rounds
reminder = 3600         # repeat an unresolved alert every N seconds (0 = never)
daily_report = "09:00"  # local time for a daily summary ("" to disable)
# hostname = "web-01"   # name shown in messages (default: system hostname)

[[check]]
type = "cpu"
warning = 85
critical = 95
confirm = 3             # alert only after 3 bad rounds in a row

[[check]]
type = "memory"
warning = 85
critical = 95
confirm = 2

[[check]]
type = "disk"
path = "/"
warning = 80
critical = 90

[[check]]
type = "load"
warning = 1.5           # load per CPU core
critical = 3
confirm = 5

[[check]]
type = "http"
name = "website"
url = "https://example.com/"
expect_status = 200
# contains = "Welcome"  # optional text that must appear in the page
warning = 1500          # response time in ms
critical = 5000
confirm = 2

[[check]]
type = "tls"
host = "example.com"
warning = 21            # days left on the certificate
critical = 7

[[check]]
type = "tcp"
name = "postgres"
host = "127.0.0.1"
port = 5432

[[check]]
type = "systemd"
unit = "nginx"

# [[check]]
# type = "process"
# process = "gunicorn"
# min_count = 2
"""
