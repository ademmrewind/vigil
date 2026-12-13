import asyncio
from dataclasses import dataclass, field

import pytest

from vigil.bot import Vigil
from vigil.checks import Check, Result, Status
from vigil.config import Config, TelegramConfig
from vigil.messages import duration, event_text, parse_duration
from vigil.monitor import Monitor
from vigil.telegram import Telegram, TelegramError, split_message

OK = Result(Status.OK, "fine", 1)
WARN = Result(Status.WARNING, "getting full", 85)
CRIT = Result(Status.CRITICAL, "full", 99)


@dataclass
class Scripted(Check):
    """A check that returns pre-programmed results."""

    script: list = field(default_factory=list)
    kind: str = field(default="scripted", init=False)

    def run(self) -> Result:
        item = self.script.pop(0) if self.script else OK
        if isinstance(item, Exception):
            raise item
        return item


def feed(monitor, check, results, start=0.0, step=60.0):
    events = []
    for i, result in enumerate(results):
        events += monitor.record(check, result, start + i * step)
    return [e.kind for e in events]


# ------------------------------------------------------------- monitor
def test_alert_and_resolve():
    check = Scripted(name="disk")
    m = Monitor([check])
    assert feed(m, check, [OK, CRIT, CRIT, OK]) == ["alert", "resolved"]
    assert m.overall() is Status.OK


def test_confirm_rides_out_spikes():
    check = Scripted(name="cpu", confirm=3)
    m = Monitor([check])
    assert feed(m, check, [CRIT, CRIT, OK, CRIT, CRIT]) == []
    assert feed(m, check, [CRIT], start=1000) == ["alert"]


def test_escalate_improve_and_reminders():
    check = Scripted(name="disk")
    m = Monitor([check], reminder=120)
    kinds = feed(m, check, [WARN, WARN, WARN, CRIT, WARN, OK])
    assert kinds == ["alert", "reminder", "escalate", "improve", "resolved"]


def test_resolved_reports_duration():
    check = Scripted(name="site")
    m = Monitor([check])
    m.record(check, CRIT, 100)
    [event] = m.record(check, OK, 100 + 3 * 3600)
    assert event.kind == "resolved" and event.previous is Status.CRITICAL
    assert "after 3h" in event_text(event, "web-01")


def test_reminders_can_be_disabled():
    check = Scripted(name="disk")
    m = Monitor([check], reminder=0)
    assert feed(m, check, [CRIT] * 10) == ["alert"]


def test_check_errors_become_critical():
    check = Scripted(name="x")
    m = Monitor([check])
    [event] = m.record_error(check, RuntimeError("boom"), 0)
    assert event.result.status is Status.CRITICAL and "boom" in event.result.summary


# ------------------------------------------------------------ messages
def test_durations():
    assert [duration(s) for s in (5, 600, 3 * 3600 + 120, 3 * 86400)] == [
        "5s",
        "10m",
        "3h 2m",
        "3d",
    ]
    assert parse_duration("30m") == 1800
    assert parse_duration("2h") == 7200
    assert parse_duration("45") == 2700
    with pytest.raises(ValueError):
        parse_duration("-1h")


def test_html_is_escaped():
    check = Scripted(name="<b>evil</b>")
    m = Monitor([check])
    [event] = m.record(check, Result(Status.CRITICAL, "a < b & c"), 0)
    text = event_text(event, "host")
    assert "&lt;b&gt;evil" in text and "a &lt; b &amp; c" in text


def test_split_long_messages():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
    chunks = split_message(text, limit=1000)
    assert all(len(c) <= 1000 for c in chunks)
    assert "\n".join(chunks) == text


# ----------------------------------------------------------------- bot
class FakeTelegram(Telegram):
    def __init__(self):
        self.sent: list[tuple[int, str]] = []
        self.calls: list[str] = []
        super().__init__("token", transport=self._transport)

    def _transport(self, method, payload, timeout):
        self.calls.append(method)
        if method == "sendMessage":
            self.sent.append((payload["chat_id"], payload["text"]))
            return {"ok": True, "result": {}}
        if method == "getUpdates":
            return {"ok": True, "result": [{"update_id": 7, "message": {"text": "/status"}}]}
        return {"ok": False, "description": "Unauthorized"}


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def make_bot(*checks, chats=(42,)):
    config = Config(
        telegram=TelegramConfig(token="t", chat_ids=list(chats)),
        checks=list(checks),
        interval=60,
        reminder=3600,
        daily_report=None,
        hostname="web-01",
    )
    tg = FakeTelegram()
    clock = Clock()
    return Vigil(config, tg, clock=clock), tg, clock


def msg(text, chat=42):
    return {"chat": {"id": chat}, "text": text}


def test_round_sends_alert_and_recovery():
    check = Scripted(name="disk /", script=[CRIT, OK])
    bot, tg, clock = make_bot(check)

    async def scenario():
        for event in await bot.run_round():
            await bot.notify(event_text(event, "web-01"))
        clock.now += 600
        for event in await bot.run_round():
            await bot.notify(event_text(event, "web-01"))

    asyncio.run(scenario())
    texts = [t for _, t in tg.sent]
    assert texts[0].startswith("🔴 Critical: <b>disk /</b> on web-01")
    assert texts[1].startswith("✅ Resolved: <b>disk /</b>") and "after 10m" in texts[1]


def test_crashing_check_does_not_stop_the_round():
    good = Scripted(name="good", script=[OK])
    bad = Scripted(name="bad", script=[RuntimeError("kaput")])
    bot, tg, _ = make_bot(good, bad)
    events = asyncio.run(bot.run_round())
    assert [e.check.name for e in events] == ["bad"]
    assert bot.monitor.states["good"].status is Status.OK


def test_commands_and_authorisation():
    check = Scripted(name="disk /", script=[WARN])
    bot, tg, clock = make_bot(check)

    async def scenario():
        await bot.handle(msg("/status", chat=999))  # stranger: ignored
        await bot.handle(msg("/id", chat=999))  # but /id always answers
        await bot.handle(msg("/check"))
        await bot.handle(msg("/problems"))
        await bot.handle(msg("/mute 30m"))
        assert bot.monitor.is_muted(clock.now)
        await bot.notify("should be silenced")
        await bot.handle(msg("/unmute"))
        await bot.handle(msg("/status@my_vigil_bot"))
        await bot.handle(msg("/nonsense"))
        await bot.handle(msg("not a command"))

    asyncio.run(scenario())
    to_stranger = [t for c, t in tg.sent if c == 999]
    assert to_stranger == ["This chat's id is <code>999</code>"]
    mine = [t for c, t in tg.sent if c == 42]
    assert any("⚠️ Warning: <b>disk /</b>" in t for t in mine)
    assert any(t.startswith("⚠️ <b>disk /</b>: getting full") for t in mine)  # /problems
    assert any("muted for 30m" in t for t in mine)
    assert not any("should be silenced" in t for t in mine)
    assert any("Alerts are on again" in t for t in mine)
    assert mine[-1].startswith("Unknown command")


def test_telegram_errors_are_raised_without_token():
    tg = FakeTelegram()
    with pytest.raises(TelegramError, match="Unauthorized"):
        tg.me()
    assert tg.updates() and tg.offset == 8


def test_daily_text():
    check = Scripted(name="site", script=[CRIT])
    bot, _, _ = make_bot(check)
    asyncio.run(bot.run_round())
    assert bot.daily_text().startswith("📋 Daily report: 1 open problem(s).")
