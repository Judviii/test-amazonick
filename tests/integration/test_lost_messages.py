"""Redis is a delivery channel, not a source of truth: if it loses messages
(restart without persistence, failover), the reconciler notices pending work
that stopped moving and sends new messages. Postgres still has every handoff.
"""

from datetime import timedelta

import pytest

from app.bootstrap import Container
from app.domain.values import HandoffStatus
from tests.fakes import FakeClock
from tests.integration.conftest import (
    ACME,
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
