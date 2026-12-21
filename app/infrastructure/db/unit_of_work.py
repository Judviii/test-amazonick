from types import TracebackType
from typing import Self

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncTransaction

from app.domain.events import WorkScheduled
from app.domain.handoff import Handoff
from app.infrastructure.db.mapping import event_to_row
from app.infrastructure.db.repositories import SqlCompanyRepository, SqlHandoffRepository
from app.infrastructure.db.tables import handoff_events, outbox


class SqlUnitOfWork:
    """A Postgres transaction around one business step.

    On commit, every event raised by a tracked handoff goes to its history, and
    every `WorkScheduled` event also becomes an outbox message, in the same
    transaction as the state change itself. This is the transactional outbox:
    a state change and its "please process me" message can never diverge.
    """

    handoffs: SqlHandoffRepository
    companies: SqlCompanyRepository

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def __aenter__(self) -> Self:
        self._connection: AsyncConnection = await self._engine.connect()
        self._transaction: AsyncTransaction = await self._connection.begin()
        self.handoffs = SqlHandoffRepository(self._connection)
        self.companies = SqlCompanyRepository(self._connection)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._transaction.is_active:
            await self._transaction.rollback()
        await self._connection.close()

    async def commit(self) -> None:
        for handoff in await self.handoffs.save_changes():
            await self._store_events(handoff)
        await self._transaction.commit()

    async def _store_events(self, handoff: Handoff) -> None:
        events = handoff.collect_events()
        if not events:
            return
        await self._connection.execute(
            insert(handoff_events), [event_to_row(handoff.id, event) for event in events]
        )
        messages = [
            {
                "handoff_id": handoff.id,
                "company_id": handoff.company_id,
                "available_at": event.available_at,
            }
            for event in events
            if isinstance(event, WorkScheduled)
        ]
        if messages:
            await self._connection.execute(insert(outbox), messages)
