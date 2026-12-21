"""What the business processes need from the outside world.

Processes depend on these protocols only; infrastructure provides the
implementations and `bootstrap.py` wires them together.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from types import TracebackType
from typing import Any, Protocol, Self

from app.domain.company import Company
from app.domain.handoff import Handoff
from app.domain.outcomes import CrmOutcome
from app.domain.values import (
    CompanyId,
    CrmCapabilities,
    EventId,
    HandoffId,
    HandoffStatus,
    Payload,
)


class Clock(Protocol):
    def now(self) -> datetime: ...


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """A stored domain event, as an operator reads it."""

    type: str
    data: dict[str, Any]
    occurred_at: datetime


class HandoffRepository(Protocol):
    async def add(self, handoff: Handoff) -> bool:
        """Store a new handoff. Return False if its event id is already taken."""
        ...

    async def get(self, handoff_id: HandoffId, *, for_update: bool = False) -> Handoff | None: ...

    async def get_by_event(self, company_id: CompanyId, event_id: EventId) -> Handoff | None: ...

    async def lock_expired_leases(self, now: datetime, limit: int) -> list[Handoff]:
        """Lock handoffs whose worker's lease ran out, skipping ones others hold."""
        ...

    async def lock_overdue(self, due_before: datetime, limit: int) -> list[Handoff]:
        """Lock pending handoffs that should have been attempted before `due_before`."""
        ...

    async def list_by_status(
        self, company_id: CompanyId, status: HandoffStatus, limit: int
    ) -> list[Handoff]: ...

    async def history(self, handoff_id: HandoffId) -> list[HistoryEntry]: ...


class CompanyRepository(Protocol):
    async def get(self, company_id: CompanyId) -> Company | None: ...


class CrmGateway(Protocol):
    """One company's CRM account. Implementations translate transport errors into
    outcomes and must never raise for an ordinary CRM failure."""

    @property
    def capabilities(self) -> CrmCapabilities: ...

    async def create_callback(self, payload: Payload, idempotency_key: str) -> CrmOutcome: ...


class CrmDirectory(Protocol):
    """Finds the CRM account (credentials, endpoint) of a company."""

    def for_company(self, company: Company) -> CrmGateway: ...


class CrmThrottle(Protocol):
    """Per-company limits on CRM calls: a rate (token bucket) and a cap on calls
    in flight. Shared by all workers."""

    async def acquire(
        self, company: Company, handoff_id: HandoffId, now: datetime
    ) -> timedelta | None:
        """Take a token and an in-flight slot. Return None if granted, otherwise
        how long to wait before trying again."""
        ...

    async def release(self, company_id: CompanyId, handoff_id: HandoffId) -> None: ...


class DeliveryQueue(Protocol):
    async def backlog(self, company_id: CompanyId) -> int:
        """Messages for this company that are waiting or in flight."""
        ...


class UnitOfWork(Protocol):
    """One database transaction. Changes to loaded handoffs, their history and
    the outbox messages they produce are committed together or not at all."""

    @property
    def handoffs(self) -> HandoffRepository: ...

    @property
    def companies(self) -> CompanyRepository: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...
