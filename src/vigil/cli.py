"""``vigil init | check | test | run``."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sys
import time
from pathlib import Path

from . import __version__
from .checks import Status
from .config import EXAMPLE, ConfigError, load
from .monitor import Monitor
from .telegram import Telegram, TelegramError


def _check_once(path: str) -> int:
    config = load(path, need_telegram=False)
    monitor = Monitor(config.checks)
    width = max(len(c.name) for c in config.checks)
    now = time.time()
    for check in config.checks:
        try:
            result = check.run()
        except Exception as error:
            monitor.record_error(check, error, now)
        else:
            monitor.record(check, result, now)
        state = monitor.states[check.name]
        summary = state.last.summary if state.last else ""
        print(f"{state.status.label:<9} {check.name:<{width}}  {summary}")
    overall = monitor.overall()
    print(f"\nOverall: {overall.label}")
    return int(overall)


def _test_telegram(path: str) -> int:
    config = load(path)
    assert config.telegram
    telegram = Telegram(config.telegram.token)
    me = telegram.me()
    print(f"Bot: @{me.get('username')} ({me.get('first_name')})")
    for chat_id in config.telegram.chat_ids:
        telegram.send(chat_id, f"👋 Test message from vigil on <b>{config.hostname}</b>.")
        print(f"Sent a test message to {chat_id}")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            with contextlib.suppress(ValueError, OSError):
                stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        prog="vigil", description="Self-hosted server monitor that reports on Telegram."
    )
    parser.add_argument("--version", action="version", version=f"vigil {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    init = sub.add_parser("init", help="write an example config file")
    init.add_argument("path", nargs="?", default="vigil.toml")
    init.add_argument("--force", action="store_true", help="overwrite an existing file")
    for name, help_text in (
        ("check", "run every check once and print the results (exit code = worst status)"),
        ("test", "check the bot token and send a test message"),
        ("run", "start monitoring"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("-c", "--config", default="vigil.toml")
        p.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    try:
        if args.command == "init":
            path = Path(args.path)
            if path.exists() and not args.force:
                print(f"{path} already exists (use --force to overwrite)", file=sys.stderr)
                return 2
            path.write_text(EXAMPLE, encoding="utf-8")
            print(
                f"Wrote {path}. Edit it, set VIGIL_TELEGRAM_TOKEN, then run: vigil check -c {path}"
            )
            return 0
        if args.command == "check":
            return _check_once(args.config)
        if args.command == "test":
            return _test_telegram(args.config)

        from .bot import Vigil

        config = load(args.config)
        assert config.telegram
        asyncio.run(Vigil(config, Telegram(config.telegram.token)).run())
        return 0
    except (ConfigError, TelegramError) as error:
        print(f"vigil: {error}", file=sys.stderr)
        return int(Status.CRITICAL) + 1
