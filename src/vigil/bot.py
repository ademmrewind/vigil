"""The running service: check loop, Telegram command loop and daily report."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import time
from datetime import datetime, timedelta
from typing import Any

import psutil

from . import __version__
from .checks import Check, Result
from .config import Config
from .messages import HELP, duration, event_text, parse_duration, status_text
from .monitor import Event, Monitor
from .telegram import Telegram, TelegramError

log = logging.getLogger(__name__)


class Vigil:
    def __init__(self, config: Config, telegram: Telegram, *, clock=time.time):
        assert config.telegram is not None
        self.config = config
        self.telegram = telegram
        self.chat_ids = set(config.telegram.chat_ids)
        self.monitor = Monitor(config.checks, reminder=config.reminder)
        self.clock = clock
        self.started = clock()
        self.rounds = 0
        self._stop = asyncio.Event()

    # -------------------------------------------------------------- output
    async def notify(self, text: str, *, force: bool = False) -> None:
        if not force and self.monitor.is_muted(self.clock()):
            log.info("muted, not sending: %s", text.splitlines()[0])
            return
        for chat_id in self.chat_ids:
            await self.reply(chat_id, text)

    async def reply(self, chat_id: int, text: str) -> None:
        try:
            await asyncio.to_thread(self.telegram.send, chat_id, text)
        except TelegramError as error:
            log.warning("could not message %s: %s", chat_id, error)

    # -------------------------------------------------------------- checks
    async def _run_one(self, check: Check) -> tuple[Check, Result | BaseException]:
        try:
            return check, await asyncio.wait_for(asyncio.to_thread(check.run), timeout=60)
        except Exception as error:  # a broken check must not stop the others
            return check, error

    async def run_round(self) -> list[Event]:
        results = await asyncio.gather(*(self._run_one(c) for c in self.config.checks))
        now = self.clock()
        events: list[Event] = []
        for check, outcome in results:
            if isinstance(outcome, BaseException):
                log.exception("check %s failed", check.name, exc_info=outcome)
                events += self.monitor.record_error(check, outcome, now)
            else:
                events += self.monitor.record(check, outcome, now)
        self.rounds += 1
        return events

    async def check_loop(self) -> None:
        while not self._stop.is_set():
            started = self.clock()
            for event in await self.run_round():
                log.info("%s: %s %s", event.kind, event.check.name, event.result.summary)
                await self.notify(event_text(event, self.config.hostname))
            await self._sleep(self.config.interval - (self.clock() - started))

    # ------------------------------------------------------------ commands
    async def handle(self, message: dict[str, Any]) -> None:
        chat_id = message.get("chat", {}).get("id")
        text = (message.get("text") or "").strip()
        if not chat_id or not text.startswith("/"):
            return
        command, _, arg = text.partition(" ")
        command = command.split("@", 1)[0].lower()  # "/status@my_bot" in groups

        if command == "/id":
            await self.reply(chat_id, f"This chat's id is <code>{chat_id}</code>")
            return
        if chat_id not in self.chat_ids:
            log.warning("ignored %s from unauthorised chat %s", command, chat_id)
            return

        now = self.clock()
        if command in ("/start", "/help"):
            await self.reply(chat_id, HELP)
        elif command == "/status":
            await self.reply(chat_id, status_text(self.monitor, self.config.hostname, now=now))
        elif command == "/check":
            await self.reply(chat_id, "⏳ Running all checks…")
            events = await self.run_round()
            for event in events:
                await self.notify(event_text(event, self.config.hostname))
            await self.reply(
                chat_id, status_text(self.monitor, self.config.hostname, now=self.clock())
            )
        elif command == "/problems":
            problems = self.monitor.problems()
            if not problems:
                await self.reply(chat_id, "✅ No problems.")
            else:
                lines = [
                    f"{s.status.icon} <b>{c.name}</b>: {s.last.summary if s.last else ''}"
                    f" · for {duration(now - s.since)}"
                    for c, s in problems
                ]
                await self.reply(chat_id, "\n".join(lines))
        elif command == "/mute":
            try:
                seconds = parse_duration(arg) if arg.strip() else 3600
            except ValueError:
                await self.reply(chat_id, "Usage: /mute 30m (units: s, m, h, d)")
                return
            self.monitor.muted_until = now + seconds
            until = datetime.now() + timedelta(seconds=seconds)
            await self.notify(
                f"🔕 Alerts muted for {duration(seconds)} (until {until:%H:%M}).", force=True
            )
        elif command == "/unmute":
            self.monitor.muted_until = 0
            await self.notify("🔔 Alerts are on again.", force=True)
        elif command == "/uptime":
            boot = psutil.boot_time()
            await self.reply(
                chat_id,
                f"🖥 {self.config.hostname} up for {duration(now - boot)}\n"
                f"👁 vigil {__version__} up for {duration(now - self.started)}, "
                f"{self.rounds} check rounds",
            )
        else:
            await self.reply(chat_id, "Unknown command. /help lists what I understand.")

    async def poll_loop(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                updates = await asyncio.to_thread(self.telegram.updates, 30)
                backoff = 1.0
            except TelegramError as error:
                log.warning("polling failed: %s (retrying in %.0fs)", error, backoff)
                await self._sleep(backoff)
                backoff = min(backoff * 2, 300)
                continue
            for update in updates:
                if "message" in update:
                    try:
                        await self.handle(update["message"])
                    except Exception:
                        log.exception("command failed")

    # --------------------------------------------------------------- daily
    def daily_text(self) -> str:
        problems = self.monitor.problems()
        head = "📋 Daily report: " + (
            "all checks are fine." if not problems else f"{len(problems)} open problem(s)."
        )
        return head + "\n\n" + status_text(self.monitor, self.config.hostname, now=self.clock())

    async def daily_loop(self) -> None:
        if not self.config.daily_report:
            return
        hour, minute = map(int, self.config.daily_report.split(":"))
        while not self._stop.is_set():
            now = datetime.now()
            target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            await self._sleep((target - now).total_seconds())
            if not self._stop.is_set():
                await self.notify(self.daily_text(), force=True)

    # ----------------------------------------------------------- lifecycle
    async def _sleep(self, seconds: float) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=max(0.0, seconds))

    def stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, self.stop)
        await self.notify(
            f"👁 vigil {__version__} started on <b>{self.config.hostname}</b> "
            f"with {len(self.config.checks)} checks every {duration(self.config.interval)}.",
            force=True,
        )
        tasks = [
            asyncio.create_task(self.check_loop()),
            asyncio.create_task(self.poll_loop()),
            asyncio.create_task(self.daily_loop()),
        ]
        await self._stop.wait()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.notify(f"👋 vigil stopped on {self.config.hostname}.", force=True)
