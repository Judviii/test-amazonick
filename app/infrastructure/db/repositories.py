from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Select, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from app.application.ports import HistoryEntry
from app.domain.company import Company
from app.domain.handoff import Handoff
from app.domain.values import CompanyId, EventId, HandoffId, HandoffStatus
from app.infrastructure.db.mapping import company_from_row, handoff_from_row, handoff_to_row
from app.infrastructure.db.tables import companies, handoff_events, handoffs


class ConcurrentUpdate(Exception):
    pass


class SqlHandoffRepository:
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

    async def companies_with_overdue(self, due_before: datetime) -> list[CompanyId]:
        overdue = select(handoffs.c.id).where(
            handoffs.c.company_id == companies.c.id,
            handoffs.c.status == HandoffStatus.PENDING,
            handoffs.c.next_attempt_at < due_before,
        )
        statement = select(companies.c.id).where(overdue.exists()).order_by(companies.c.id)
        rows = await self._connection.execute(statement)
        return [CompanyId(company_id) for company_id in rows.scalars()]

    async def lock_overdue(
        self, company_ids: Sequence[CompanyId], due_before: datetime, limit: int
    ) -> list[Handoff]:
        if not company_ids:
            return []
        statement = (
            select(handoffs)
            .where(
                handoffs.c.company_id.in_(company_ids),
                handoffs.c.status == HandoffStatus.PENDING,
                handoffs.c.next_attempt_at < due_before,
            )
            .order_by(handoffs.c.next_attempt_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        rows = (await self._connection.execute(statement)).mappings().all()
        return [self._track(handoff_from_row(row)) for row in rows]

    async def list_by_status(
        self, company_id: CompanyId, status: HandoffStatus, limit: int
    ) -> list[Handoff]:
        statement = (
            select(handoffs)
            .where(handoffs.c.company_id == company_id, handoffs.c.status == status)
            .order_by(handoffs.c.created_at)
            .limit(limit)
        )
        rows = (await self._connection.execute(statement)).mappings().all()
        return [handoff_from_row(row) for row in rows]

    async def history(self, handoff_id: HandoffId) -> list[HistoryEntry]:
        statement = (
            select(handoff_events.c.type, handoff_events.c.data, handoff_events.c.occurred_at)
            .where(handoff_events.c.handoff_id == handoff_id)
            .order_by(handoff_events.c.id)
        )
        rows = (await self._connection.execute(statement)).mappings().all()
        return [HistoryEntry(row["type"], row["data"], row["occurred_at"]) for row in rows]

    async def save_changes(self) -> list[Handoff]:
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
