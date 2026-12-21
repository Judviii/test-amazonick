"""Test doubles shared by unit and integration tests."""

import asyncio
from datetime import datetime, timedelta

from app.application.ports import CrmDirectory, CrmGateway
from app.domain.company import Company
from app.domain.outcomes import CrmOutcome
from app.domain.values import CrmCapabilities, Payload


class FakeClock:
    """A clock that only moves when the test says so."""

    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> None:
        self._now += delta


class ProcessKilled(Exception):
    """Stands for the worker process dying at this exact point."""


class CrashAfterCrmCall:
    """The CRM call succeeds at the CRM, then the worker dies before recording it."""

    def __init__(self, inner: CrmDirectory) -> None:
        self._inner = inner

    def for_company(self, company: Company) -> CrmGateway:
        return _CrashAfterCall(self._inner.for_company(company))


class StallBeforeCrmCall:
    """The worker freezes (GC pause, VM migration) after taking its lease and
    before its request reaches the CRM, until the test calls `resume()`."""

    def __init__(self, inner: CrmDirectory) -> None:
        self._inner = inner
        self.stalled = asyncio.Event()
        self._resumed = asyncio.Event()

    def for_company(self, company: Company) -> CrmGateway:
        return _StallBeforeCall(self._inner.for_company(company), self)

    def resume(self) -> None:
        self._resumed.set()

    async def wait_until_resumed(self) -> None:
        self.stalled.set()
        await self._resumed.wait()


class _CrashAfterCall:
    def __init__(self, inner: CrmGateway) -> None:
        self._inner = inner

    @property
    def capabilities(self) -> CrmCapabilities:
        return self._inner.capabilities

    async def create_callback(self, payload: Payload, idempotency_key: str) -> CrmOutcome:
        await self._inner.create_callback(payload, idempotency_key)
        raise ProcessKilled


class _StallBeforeCall:
    def __init__(self, inner: CrmGateway, control: StallBeforeCrmCall) -> None:
        self._inner = inner
        self._control = control

    @property
    def capabilities(self) -> CrmCapabilities:
        return self._inner.capabilities

    async def create_callback(self, payload: Payload, idempotency_key: str) -> CrmOutcome:
        await self._control.wait_until_resumed()
        return await self._inner.create_callback(payload, idempotency_key)
