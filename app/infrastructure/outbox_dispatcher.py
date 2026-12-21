from collections.abc import Sequence
from typing import Protocol

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from app.application.ports import Clock
from app.domain.values import CompanyId, HandoffId
from app.infrastructure.db.tables import outbox
from app.infrastructure.redis.streams import DeliveryMessage


class Publisher(Protocol):
    async def publish(self, messages: Sequence[DeliveryMessage]) -> None: ...


class OutboxDispatcher:
    """Relays due outbox messages to the delivery channel.

    Guarantee: at least once. Rows are locked with SKIP LOCKED, so several
    dispatchers can run side by side. If we crash after publishing but before
    the commit, the batch is published again; consumers treat messages as hints
    and Postgres rejects the duplicate work.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        publisher: Publisher,
        clock: Clock,
        batch_size: int = 500,
    ) -> None:
        self._engine = engine
        self._publisher = publisher
        self._clock = clock
        self._batch_size = batch_size

    async def dispatch_due(self) -> int:
        now = self._clock.now()
        async with self._engine.begin() as connection:
            rows = (
                await connection.execute(
                    select(outbox.c.id, outbox.c.handoff_id, outbox.c.company_id)
                    .where(outbox.c.published_at.is_(None), outbox.c.available_at <= now)
                    .order_by(outbox.c.available_at)
                    .limit(self._batch_size)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            if not rows:
                return 0

            await self._publisher.publish(
                [
                    DeliveryMessage(HandoffId(row.handoff_id), CompanyId(row.company_id))
                    for row in rows
                ]
            )
            await connection.execute(
                update(outbox)
                .where(outbox.c.id.in_([row.id for row in rows]))
                .values(published_at=now)
            )
        return len(rows)
