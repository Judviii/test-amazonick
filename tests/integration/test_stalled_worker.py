# Scenario 4. Invariant: a stale worker never overwrites a newer owner's state; its
# late answer is kept, and a late confirmation settles a review.
# Not guaranteed: with CRM B, a stale call that resumes after an operator
# re-sent the request creates a second task. Fencing protects our DB, not the CRM.

import asyncio

import pytest

from app.application.processes.recovery import Operator, Requeue, Target
from app.bootstrap import Container
from app.domain.values import CompanyId, HandoffId, HandoffStatus, OperatorId
from tests.fakes import FakeClock, StallBeforeCrmCall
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


async def stall_and_expire(
    container: Container,
    make_delivery: DeliveryFactory,
    clock: FakeClock,
    company_id: CompanyId,
) -> tuple[HandoffId, StallBeforeCrmCall, asyncio.Task[object]]:
    handoff_id = await accept(container, company_id)
    stall = StallBeforeCrmCall(container.crm)
    stale_worker = asyncio.create_task(make_delivery(worker="stale", crm=stall).deliver(handoff_id))
    await stall.stalled.wait()

    clock.advance(container.settings.lease_ttl)
    await container.reconciliation().recover_expired_leases()
    return handoff_id, stall, stale_worker


async def test_crm_a_new_owner_completes_and_the_stale_worker_cannot_interfere(
    container: Container, make_delivery: DeliveryFactory, clock: FakeClock
) -> None:
    handoff_id, stall, stale_worker = await stall_and_expire(container, make_delivery, clock, ACME)
    clock.advance((await load(container, handoff_id)).next_attempt_at - clock.now())
    await make_delivery(worker="fresh").deliver(handoff_id)
    completed = await load(container, handoff_id)

    stall.resume()
    await stale_worker

    handoff = await load(container, handoff_id)
    assert handoff.status is HandoffStatus.COMPLETED
    assert handoff.external_id == completed.external_id
    crm = crm_account(container, ACME)
    assert (crm.calls, len(crm.tasks)) == (2, 1)  # the stale call hit the same key
    assert (await history(container, handoff_id))[-1] == "LateOutcomeObserved"


async def test_crm_b_late_confirmation_settles_the_review(
    container: Container, make_delivery: DeliveryFactory, clock: FakeClock
) -> None:
    handoff_id, stall, stale_worker = await stall_and_expire(
        container, make_delivery, clock, GLOBEX
    )
    assert (await load(container, handoff_id)).status is HandoffStatus.NEEDS_REVIEW

    stall.resume()
    await stale_worker

    handoff = await load(container, handoff_id)
    crm = crm_account(container, GLOBEX)
    assert handoff.status is HandoffStatus.COMPLETED
    assert [task.external_id for task in crm.tasks] == [handoff.external_id]
    assert (await history(container, handoff_id))[-2:] == [
        "LateOutcomeObserved",
        "HandoffCompleted",
    ]


async def test_crm_b_stale_call_after_an_operator_resend_creates_a_duplicate(
    container: Container, make_delivery: DeliveryFactory, clock: FakeClock
) -> None:
    # Documents the limit, not a guarantee: nothing on our side can stop a call
    # that is already on its way to a CRM without idempotency.
    handoff_id, stall, stale_worker = await stall_and_expire(
        container, make_delivery, clock, GLOBEX
    )
    seen = await load(container, handoff_id)
    operator = Operator(OperatorId("ops-1"), frozenset({GLOBEX}))
    await container.recovery().decide(
        operator,
        Target(GLOBEX, handoff_id, seen.version),
        Requeue(confirmed_absent_in_crm=True),
        "not in CRM yet",
    )
    await make_delivery(worker="fresh").deliver(handoff_id)

    stall.resume()
    await stale_worker

    handoff = await load(container, handoff_id)
    crm = crm_account(container, GLOBEX)
    assert handoff.status is HandoffStatus.COMPLETED
    assert len(crm.tasks) == 2
    assert handoff.external_id == crm.tasks[0].external_id
    assert (await history(container, handoff_id))[-1] == "LateOutcomeObserved"
