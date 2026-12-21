"""Test doubles shared by unit and integration tests."""

from datetime import datetime, timedelta


class FakeClock:
    """A clock that only moves when the test says so."""

    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> None:
        self._now += delta
