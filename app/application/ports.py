"""What the business processes need from the outside world.

Processes depend on these protocols only; infrastructure provides the
implementations and `bootstrap.py` wires them together.
"""

from datetime import datetime
from types import TracebackType
from typing import Protocol, Self

from app.domain.company import Company
from app.domain.handoff import Handoff
from app.domain.values import CompanyId, EventId, HandoffId


class Clock(Protocol):
    def now(self) -> datetime: ...


class HandoffRepository(Protocol):
    async def add(self, handoff: Handoff) -> bool:
        """Store a new handoff. Return False if its event id is already taken."""
        ...

    async def get(self, handoff_id: HandoffId, *, for_update: bool = False) -> Handoff | None: ...

    async def get_by_event(self, company_id: CompanyId, event_id: EventId) -> Handoff | None: ...


class CompanyRepository(Protocol):
    async def get(self, company_id: CompanyId) -> Company | None: ...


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
