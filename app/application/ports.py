from collections.abc import Sequence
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
    type: str
    data: dict[str, Any]
    occurred_at: datetime


class HandoffRepository(Protocol):
    async def add(self, handoff: Handoff) -> bool: ...

    async def get(self, handoff_id: HandoffId, *, for_update: bool = False) -> Handoff | None: ...

    async def get_by_event(self, company_id: CompanyId, event_id: EventId) -> Handoff | None: ...

    async def lock_expired_leases(self, now: datetime, limit: int) -> list[Handoff]: ...

    async def companies_with_overdue(self, due_before: datetime) -> list[CompanyId]: ...

    async def lock_overdue(
        self, company_ids: Sequence[CompanyId], due_before: datetime, limit: int
    ) -> list[Handoff]: ...

    async def list_by_status(
        self, company_id: CompanyId, status: HandoffStatus, limit: int
    ) -> list[Handoff]: ...

    async def history(self, handoff_id: HandoffId) -> list[HistoryEntry]: ...


class CompanyRepository(Protocol):
    async def get(self, company_id: CompanyId) -> Company | None: ...


class CrmGateway(Protocol):
    @property
    def capabilities(self) -> CrmCapabilities: ...

    async def create_callback(self, payload: Payload, idempotency_key: str) -> CrmOutcome: ...


class CrmDirectory(Protocol):
    def for_company(self, company: Company) -> CrmGateway: ...


class CrmThrottle(Protocol):
    async def acquire(
        self, company: Company, handoff_id: HandoffId, now: datetime
    ) -> timedelta | None: ...

    async def release(self, company_id: CompanyId, handoff_id: HandoffId) -> None: ...


class DeliveryQueue(Protocol):
    async def backlogs(self, company_ids: Sequence[CompanyId]) -> dict[CompanyId, int]: ...


class UnitOfWork(Protocol):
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
