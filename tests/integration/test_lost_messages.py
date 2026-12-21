# Invariant: if Redis loses messages, the reconciler re-sends pending work that
# stopped moving. Postgres still has every handoff.

from datetime import timedelta

import pytest

from app.application.processes.reconciliation import ReconciliationProcess
from app.bootstrap import Container
from app.domain.values import HandoffStatus
from app.infrastructure.redis.streams import RedisDeliveryQueue, stream_key
from tests.fakes import FakeClock
from tests.integration.conftest import (
    ACME,
    GLOBEX,
    DeliveryFactory,
    accept,
    history,
    load,
    streamed_handoff_ids,
)

pytestmark = pytest.mark.integration

PAST_GRACE = timedelta(minutes=6)


async def test_work_lost_in_redis_is_redelivered(
    container: Container, make_delivery: DeliveryFactory, clock: FakeClock
) -> None:
    handoff_id = await accept(container, ACME)
    await container.dispatcher().dispatch_due()
    await container.redis.flushdb()  # Redis loses everything

    clock.advance(PAST_GRACE)
    redelivered = await container.reconciliation().redeliver_lost_messages()
    await container.dispatcher().dispatch_due()
    await make_delivery().deliver(handoff_id)

    assert redelivered == 1
    assert await streamed_handoff_ids(container, ACME) == [handoff_id]
    assert (await load(container, handoff_id)).status is HandoffStatus.COMPLETED
    assert "RedeliveryRequested" in await history(container, handoff_id)


async def test_backlog_waiting_in_redis_is_not_redelivered(
    container: Container, clock: FakeClock
) -> None:
    await accept(container, ACME)
    await container.dispatcher().dispatch_due()  # the message waits, e.g. throttled

    clock.advance(PAST_GRACE)

    assert await container.reconciliation().redeliver_lost_messages() == 0


async def test_recent_work_is_left_alone(container: Container) -> None:
    await accept(container, ACME)

    assert await container.reconciliation().redeliver_lost_messages() == 0


async def test_one_company_backlog_does_not_hide_another_company_lost_message(
    container: Container, clock: FakeClock
) -> None:
    for number in range(3):
        await accept(container, ACME, f"backlog-{number}")  # older, waiting in ACME's stream
    lost = await accept(container, GLOBEX)
    await container.dispatcher().dispatch_due()
    await container.redis.delete(stream_key(GLOBEX))  # only GLOBEX's message is lost
    reconciliation = ReconciliationProcess(
        container.unit_of_work,
        container.crm,
        RedisDeliveryQueue(container.redis),
        container.delivery_policy,
        container.clock,
        batch_size=1,
    )

    clock.advance(PAST_GRACE)
    redelivered = await reconciliation.redeliver_lost_messages()
    await container.dispatcher().dispatch_due()

    assert redelivered == 1
    assert await streamed_handoff_ids(container, GLOBEX) == [lost]
