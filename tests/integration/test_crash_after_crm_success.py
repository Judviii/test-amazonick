"""Scenario 3: a crash after the CRM accepted the request but before we recorded it.

Nothing on our side can know whether the CRM acted, so the honest invariants are:
- CRM A: the retry reuses the idempotency key, so the CRM ends with exactly one task,
  as long as recovery happens while the CRM still remembers the key;
- CRM A after the key may have expired, and CRM B always: no automatic retry; the
  handoff waits for a person, and the CRM has exactly one task.
"""

from datetime import timedelta

import pytest

from app.bootstrap import Container
from app.domain.values import HandoffId, HandoffStatus
from tests.fakes import CrashAfterCrmCall, FakeClock, ProcessKilled
from tests.integration.conftest import (
    ACME,
    GLOBEX,
    DeliveryFactory,
    accept,
    crm_account,
    history,
    load,
)

pytestmark = pytest.mark.integration


async def crash_after_crm_call(
    container: Container, make_delivery: DeliveryFactory, handoff_id: HandoffId
) -> None:
    with pytest.raises(ProcessKilled):
        await make_delivery(crm=CrashAfterCrmCall(container.crm)).deliver(handoff_id)


async def test_crm_a_recovers_with_the_same_key_and_no_duplicate(
    container: Container, make_delivery: DeliveryFactory, clock: FakeClock
) -> None:
    handoff_id = await accept(container, ACME)
    await crash_after_crm_call(container, make_delivery, handoff_id)
    assert (await load(container, handoff_id)).status is HandoffStatus.IN_PROGRESS

    clock.advance(container.settings.lease_ttl)
    await container.reconciliation().recover_expired_leases()
    retry = await load(container, handoff_id)
    clock.advance(retry.next_attempt_at - clock.now())
    await make_delivery(worker="worker-2").deliver(handoff_id)

    handoff = await load(container, handoff_id)
    crm = crm_account(container, ACME)
    assert handoff.status is HandoffStatus.COMPLETED
    assert len(crm.tasks) == 1
    assert handoff.external_id == crm.tasks[0].external_id


async def test_crm_a_goes_to_review_when_the_key_may_have_expired(
    container: Container, make_delivery: DeliveryFactory, clock: FakeClock
) -> None:
    handoff_id = await accept(container, ACME)
    await crash_after_crm_call(container, make_delivery, handoff_id)

    clock.advance(timedelta(hours=23))  # e.g. the reconciler itself was down
    await container.reconciliation().recover_expired_leases()

    assert (await load(container, handoff_id)).status is HandoffStatus.NEEDS_REVIEW
    assert len(crm_account(container, ACME).tasks) == 1


async def test_crm_b_is_never_retried_automatically(
    container: Container, make_delivery: DeliveryFactory, clock: FakeClock
) -> None:
    handoff_id = await accept(container, GLOBEX)
    await crash_after_crm_call(container, make_delivery, handoff_id)

    clock.advance(container.settings.lease_ttl)
    await container.reconciliation().recover_expired_leases()
    clock.advance(timedelta(hours=1))
    await make_delivery(worker="worker-2").deliver(handoff_id)  # a stray message arrives

    handoff = await load(container, handoff_id)
    assert handoff.status is HandoffStatus.NEEDS_REVIEW
    assert handoff.last_error is not None
    assert "duplicate" in handoff.last_error
    assert len(crm_account(container, GLOBEX).tasks) == 1
    assert (await history(container, handoff_id))[-1] == "ReviewRequired"
