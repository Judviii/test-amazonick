"""Scenario 5: duplicate or delayed queue delivery.

Invariant: a delivery message is only a hint. However many copies arrive, and
whenever they arrive, a handoff gets at most one CRM call per attempt, and a
settled handoff gets none.
"""

import asyncio
from datetime import timedelta

import pytest

from app.bootstrap import Container
from app.domain.values import HandoffStatus, WorkerId
from app.entrypoints.worker import Worker
from app.infrastructure.crm.fake_api import Fault
from app.infrastructure.redis.streams import DeliveryMessage, RedisStreamPublisher
from tests.fakes import FakeClock
from tests.integration.conftest import (
    ACME,
    GLOBEX,
    DeliveryFactory,
    accept,
    crm_account,
    load,
)

pytestmark = pytest.mark.integration


def make_worker(container: Container, name: str) -> Worker:
    worker_id = WorkerId(name)
    return Worker(
        container.consumer(worker_id),
        container.delivery(worker_id),
        container.throttle(),
        container.clock,
        concurrency=1,
        reclaim_after=container.settings.lease_ttl,
    )


async def test_concurrent_copies_of_a_message_call_the_crm_once(
    container: Container, make_delivery: DeliveryFactory
) -> None:
    handoff_id = await accept(container, GLOBEX)

    await asyncio.gather(*(make_delivery(f"worker-{n}").deliver(handoff_id) for n in range(5)))

    assert (await load(container, handoff_id)).status is HandoffStatus.COMPLETED
    assert crm_account(container, GLOBEX).calls == 1


async def test_message_arriving_after_completion_is_ignored(
    container: Container, make_delivery: DeliveryFactory
) -> None:
    handoff_id = await accept(container, GLOBEX)
    await make_delivery().deliver(handoff_id)

    late = await make_delivery("worker-2").deliver(handoff_id)

    assert late is None
    assert crm_account(container, GLOBEX).calls == 1


async def test_old_message_cannot_bring_a_scheduled_retry_forward(
    container: Container, make_delivery: DeliveryFactory, clock: FakeClock
) -> None:
    handoff_id = await accept(container, GLOBEX)
    crm_account(container, GLOBEX).inject(Fault.UNAVAILABLE)
    await make_delivery().deliver(handoff_id)

    early = await make_delivery("worker-2").deliver(handoff_id)  # a duplicate of the first one
    clock.advance(timedelta(minutes=1))
    on_time = await make_delivery("worker-2").deliver(handoff_id)

    assert early is None
    assert on_time is not None
    assert crm_account(container, GLOBEX).calls == 2


async def test_duplicates_through_redis_end_in_one_crm_task(container: Container) -> None:
    handoff_id = await accept(container, ACME)
    publisher = RedisStreamPublisher(container.redis)
    await publisher.publish([DeliveryMessage(handoff_id, ACME)] * 3)
    worker = make_worker(container, "worker-1")
    consumer = container.consumer(WorkerId("worker-1"))

    while messages := await consumer.read():
        await asyncio.gather(*(worker.handle(message) for message in messages))

    assert crm_account(container, ACME).calls == 1
    assert (await load(container, handoff_id)).status is HandoffStatus.COMPLETED


async def test_message_of_a_dead_consumer_is_reclaimed(container: Container) -> None:
    handoff_id = await accept(container, ACME)
    await container.dispatcher().dispatch_due()
    taken = await container.consumer(WorkerId("dead")).read()  # read, never acknowledged
    assert len(taken) == 1

    survivor = make_worker(container, "survivor")
    reclaimed = await container.consumer(WorkerId("survivor")).claim_abandoned(timedelta(0))
    for message in reclaimed:
        await survivor.handle(message)

    assert [message.handoff_id for message in reclaimed] == [handoff_id]
    assert (await load(container, handoff_id)).status is HandoffStatus.COMPLETED
