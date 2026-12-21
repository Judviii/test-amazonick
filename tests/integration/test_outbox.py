"""Scenario 2: a crash after persistence but before work is scheduled.

Invariant: an accepted handoff is always delivered to a worker at least once.
With the transactional outbox, "persisted" and "scheduled" are one commit, so
a crash can only delay delivery (the next dispatcher picks it up) or repeat it
(duplicates are expected and harmless). It can never lose it.
"""

import asyncio
from collections.abc import Sequence
from datetime import timedelta

import pytest
from sqlalchemy import insert

from app.application.processes.intake import IntakeReceipt, SubmitHandoff
from app.bootstrap import Container
from app.domain.values import EventId, Payload
from app.infrastructure.db.tables import outbox
from app.infrastructure.outbox_dispatcher import OutboxDispatcher
from app.infrastructure.redis.streams import DeliveryMessage, RedisStreamPublisher
from tests.fakes import FakeClock
from tests.integration.conftest import ACME, streamed_handoff_ids

pytestmark = pytest.mark.integration


class CrashAfterPublish:
    """Publishes, then dies before the dispatcher can mark the batch as sent."""

    def __init__(self, inner: RedisStreamPublisher) -> None:
        self._inner = inner

    async def publish(self, messages: Sequence[DeliveryMessage]) -> None:
        await self._inner.publish(messages)
        raise ConnectionError("process killed")


async def accept(container: Container, event_id: str = "evt-1") -> IntakeReceipt:
    command = SubmitHandoff(ACME, EventId(event_id), Payload({"phone": "+380501234567"}))
    return await container.intake().submit(command)


async def test_handoff_accepted_before_a_crash_is_still_dispatched(container: Container) -> None:
    receipt = await accept(container)
    # The API process dies here. Nothing was published yet.
    assert await streamed_handoff_ids(container, ACME) == []

    await container.dispatcher().dispatch_due()  # a dispatcher, any one, comes up

    assert await streamed_handoff_ids(container, ACME) == [receipt.handoff_id]


async def test_crash_between_publish_and_commit_repeats_delivery(container: Container) -> None:
    receipt = await accept(container)
    publisher = RedisStreamPublisher(container.redis)
    crashing = OutboxDispatcher(container.engine, CrashAfterPublish(publisher), container.clock)

    with pytest.raises(ConnectionError):
        await crashing.dispatch_due()
    await container.dispatcher().dispatch_due()

    # Delivered twice, never zero times: at-least-once is the honest guarantee.
    assert await streamed_handoff_ids(container, ACME) == [receipt.handoff_id] * 2
    assert await container.dispatcher().dispatch_due() == 0


async def test_dispatch_waits_until_a_message_is_due(
    container: Container, clock: FakeClock
) -> None:
    receipt = await accept(container)
    await container.dispatcher().dispatch_due()
    async with container.engine.begin() as connection:
        await connection.execute(
            insert(outbox).values(
                handoff_id=receipt.handoff_id,
                company_id=ACME,
                available_at=clock.now() + timedelta(seconds=30),
            )
        )

    assert await container.dispatcher().dispatch_due() == 0
    clock.advance(timedelta(seconds=30))
    assert await container.dispatcher().dispatch_due() == 1


async def test_concurrent_dispatchers_never_publish_a_message_twice(
    container: Container,
) -> None:
    for number in range(50):
        await accept(container, f"evt-{number}")
    dispatchers = [container.dispatcher() for _ in range(4)]

    published = await asyncio.gather(*(dispatcher.dispatch_due() for dispatcher in dispatchers))

    assert sum(published) == 50
    assert len(await streamed_handoff_ids(container, ACME)) == 50
