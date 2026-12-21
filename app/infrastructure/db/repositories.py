from datetime import datetime
from typing import Any

from sqlalchemy import Select, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.company import Company
from app.domain.handoff import Handoff
from app.domain.values import CompanyId, EventId, HandoffId, HandoffStatus
from app.infrastructure.db.mapping import company_from_row, handoff_from_row, handoff_to_row
from app.infrastructure.db.tables import companies, handoffs


class ConcurrentUpdate(Exception):
    """Someone changed the handoff since we loaded it; the transaction must be retried."""


class SqlHandoffRepository:
    """Tracks every handoff it hands out, so the unit of work can save what changed
    (with an optimistic version check) and collect the events they raised."""

    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection
        self._loaded_versions: dict[HandoffId, int] = {}
        self._tracked: dict[HandoffId, Handoff] = {}

    async def add(self, handoff: Handoff) -> bool:
        statement = (
            insert(handoffs)
            .values(handoff_to_row(handoff))
            .on_conflict_do_nothing(index_elements=["company_id", "event_id"])
            .returning(handoffs.c.id)
        )
        inserted = (await self._connection.execute(statement)).scalar_one_or_none()
        if inserted is None:
            return False
        self._track(handoff)
        return True

    async def get(self, handoff_id: HandoffId, *, for_update: bool = False) -> Handoff | None:
        statement = select(handoffs).where(handoffs.c.id == handoff_id)
        if for_update:
            statement = statement.with_for_update()
        return await self._load(statement)

    async def get_by_event(self, company_id: CompanyId, event_id: EventId) -> Handoff | None:
        statement = select(handoffs).where(
            handoffs.c.company_id == company_id, handoffs.c.event_id == event_id
        )
        return await self._load(statement)

    async def lock_expired_leases(self, now: datetime, limit: int) -> list[Handoff]:
        statement = (
            select(handoffs)
            .where(
                handoffs.c.status == HandoffStatus.IN_PROGRESS, handoffs.c.lease_expires_at <= now
            )
            .order_by(handoffs.c.lease_expires_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        rows = (await self._connection.execute(statement)).mappings().all()
        return [self._track(handoff_from_row(row)) for row in rows]

    async def lock_overdue(self, due_before: datetime, limit: int) -> list[Handoff]:
        statement = (
            select(handoffs)
            .where(
                handoffs.c.status == HandoffStatus.PENDING,
                handoffs.c.next_attempt_at < due_before,
            )
            .order_by(handoffs.c.next_attempt_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        rows = (await self._connection.execute(statement)).mappings().all()
        return [self._track(handoff_from_row(row)) for row in rows]

    async def save_changes(self) -> list[Handoff]:
        """Write changed handoffs; return every tracked one so its events can be stored."""
        for handoff in self._tracked.values():
            loaded_version = self._loaded_versions[handoff.id]
            if handoff.version == loaded_version:
                continue
            result = await self._connection.execute(
                update(handoffs)
                .where(handoffs.c.id == handoff.id, handoffs.c.version == loaded_version)
                .values(handoff_to_row(handoff))
            )
            if result.rowcount != 1:
                raise ConcurrentUpdate(
                    f"handoff {handoff.id} changed since version {loaded_version}"
                )
            self._loaded_versions[handoff.id] = handoff.version
        return list(self._tracked.values())

    async def _load(self, statement: Select[Any]) -> Handoff | None:
        row = (await self._connection.execute(statement)).mappings().one_or_none()
        if row is None:
            return None
        return self._track(handoff_from_row(row))

    def _track(self, handoff: Handoff) -> Handoff:
        self._tracked[handoff.id] = handoff
        self._loaded_versions[handoff.id] = handoff.version
        return handoff


class SqlCompanyRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def get(self, company_id: CompanyId) -> Company | None:
        statement = select(companies).where(companies.c.id == company_id)
        row = (await self._connection.execute(statement)).mappings().one_or_none()
        return company_from_row(row) if row else None
