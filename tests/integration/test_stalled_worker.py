"""Scenario 4: a worker stalls, loses ownership of its work, then resumes.

Invariants:
- the stale worker can never overwrite the state written by a newer owner
  (fencing token check under a row lock);
- what it learned late is kept in the history, and a late confirmation settles a
  handoff that was waiting for review;
- with CRM A the stale call reuses the idempotency key, so no duplicate task.

Not guaranteed (and not claimed): with CRM B, a stale call that resumes *after*
an operator re-sent the request creates a second task. Fencing protects our
database, not the CRM; only an idempotent CRM can protect itself.
"""

import asyncio

import pytest

from app.bootstrap import Container
from app.domain.values import CompanyId, HandoffId, HandoffStatus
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
