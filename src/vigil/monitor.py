"""Alerting state machine.

For every check the monitor remembers the last *confirmed* status. A new bad
result only becomes an alert after ``confirm`` bad rounds in a row; a good
result clears it immediately and sends a "resolved" message. Unresolved
problems are repeated every ``reminder`` seconds. Muting silences messages but
keeps tracking state, so you get the right picture when it ends.

Everything here is synchronous and takes ``now`` as an argument, which keeps
it easy to test.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .checks import Check, Result, Status


@dataclass
class CheckState:
    status: Status = Status.OK
    since: float = 0.0
    last: Result | None = None
    bad_streak: int = 0
    last_alert: float = 0.0
    errors: int = 0


@dataclass(frozen=True)
class Event:
    kind: str  # "alert", "escalate", "improve", "resolved", "reminder"
    check: Check
    result: Result
    previous: Status
    duration: float = 0.0


@dataclass
class Monitor:
    checks: list[Check]
    reminder: float = 3600.0
    states: dict[str, CheckState] = field(default_factory=dict)
    muted_until: float = 0.0

    def __post_init__(self) -> None:
        for check in self.checks:
            self.states.setdefault(check.name, CheckState())

    def is_muted(self, now: float) -> bool:
        return now < self.muted_until

    def record(self, check: Check, result: Result, now: float) -> list[Event]:
        """Feed one result; return the events worth telling someone about."""
        state = self.states[check.name]
        if not state.since:
            state.since = now
        state.last = result

        if result.status is Status.OK:
            state.bad_streak = 0
            if state.status is not Status.OK:
                previous, duration = state.status, now - state.since
                state.status, state.since = Status.OK, now
                return [Event("resolved", check, result, previous, duration)]
            return []

        state.bad_streak += 1
        if state.bad_streak < max(1, check.confirm):
            return []  # not confirmed yet; might be a spike

        if result.status != state.status:
            previous = state.status
            if previous is Status.OK:
                kind = "alert"
                state.since = now
            else:
                kind = "escalate" if result.status > previous else "improve"
            state.status = result.status
            state.last_alert = now
            return [Event(kind, check, result, previous, now - state.since)]

        if self.reminder and now - state.last_alert >= self.reminder:
            state.last_alert = now
            return [Event("reminder", check, result, state.status, now - state.since)]
        return []

    def record_error(self, check: Check, error: BaseException, now: float) -> list[Event]:
        """A check that crashed is itself a problem worth reporting."""
        self.states[check.name].errors += 1
        result = Result(Status.CRITICAL, f"check failed: {type(error).__name__}: {error}")
        return self.record(check, result, now)

    def overall(self) -> Status:
        return max((s.status for s in self.states.values()), default=Status.OK)

    def problems(self) -> list[tuple[Check, CheckState]]:
        return [
            (c, self.states[c.name]) for c in self.checks if self.states[c.name].status > Status.OK
        ]
