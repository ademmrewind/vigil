"""Telegram message text (HTML parse mode)."""

from __future__ import annotations

from html import escape

from .checks import Status
from .monitor import Event, Monitor


def duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, _ = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h" if hours else f"{days}d"


def parse_duration(text: str) -> float:
    """``"30m" -> 1800``, ``"2h" -> 7200``, ``"1d" -> 86400``, ``"45" -> 2700`` (minutes)."""
    text = text.strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if text and text[-1] in units:
        number, unit = text[:-1], units[text[-1]]
    else:
        number, unit = text, 60
    value = float(number)
    if value <= 0:
        raise ValueError("duration must be positive")
    return value * unit


def event_text(event: Event, host: str) -> str:
    check, result = event.check, event.result
    name = f"<b>{escape(check.name)}</b>"
    summary = escape(result.summary)
    host = escape(host)
    if event.kind == "alert":
        head = f"{result.status.icon} {result.status.label}: {name} on {host}"
    elif event.kind == "escalate":
        head = f"{result.status.icon} Now {result.status.label.lower()}: {name} on {host}"
    elif event.kind == "improve":
        head = f"{result.status.icon} Improved to {result.status.label.lower()}: {name} on {host}"
    elif event.kind == "resolved":
        head = f"✅ Resolved: {name} on {host} (after {duration(event.duration)})"
    else:
        state = result.status.label.lower()
        head = f"🔁 Still {state} for {duration(event.duration)}: {name} on {host}"
    return f"{head}\n{summary}"


def status_text(monitor: Monitor, host: str, *, now: float) -> str:
    overall = monitor.overall()
    lines = [f"{overall.icon} <b>{escape(host)}</b>: {overall.label.lower()}"]
    if monitor.is_muted(now):
        lines.append(f"🔕 Muted for another {duration(monitor.muted_until - now)}")
    lines.append("")
    order = sorted(monitor.checks, key=lambda c: -monitor.states[c.name].status)
    for check in order:
        state = monitor.states[check.name]
        summary = state.last.summary if state.last else "not run yet"
        since = f" · for {duration(now - state.since)}" if state.status > Status.OK else ""
        lines.append(f"{state.status.icon} <b>{escape(check.name)}</b>: {escape(summary)}{since}")
    return "\n".join(lines)


HELP = """\
<b>vigil</b> watches this server and messages you when something breaks.

/status – every check and its latest result
/check – run all checks right now
/problems – only what is wrong
/mute 30m – silence alerts (s, m, h, d; default 1h)
/unmute – resume alerts
/uptime – server and monitor uptime
/id – this chat's id (for the config file)
/help – this message"""
