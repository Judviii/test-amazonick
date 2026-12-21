# Scenario 3. Invariant: CRM A retries with the same idempotency key and ends with
# one task. CRM A with a possibly expired key (checked again right before the
# call), and CRM B: no automatic retry, the handoff goes to review and the CRM
# keeps exactly one task.

from datetime import timedelta

import pytest

from app.bootstrap import Container
from app.domain.values import HandoffId, HandoffStatus
from app.infrastructure.crm.fake_api import Fault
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


async def test_crm_a_retry_delayed_past_the_key_window_is_held_for_review(
    container: Container, make_delivery: DeliveryFactory, clock: FakeClock
) -> None:
    handoff_id = await accept(container, ACME)
    crm_account(container, ACME).inject(Fault.TIMEOUT_AFTER_PROCESSING)
    await make_delivery().deliver(handoff_id)
    assert (await load(container, handoff_id)).status is HandoffStatus.PENDING

    clock.advance(timedelta(hours=23))  # the retry was planned in time but ran late
    await make_delivery(worker="worker-2").deliver(handoff_id)

    assert (await load(container, handoff_id)).status is HandoffStatus.NEEDS_REVIEW
    assert crm_account(container, ACME).calls == 1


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
