"""Delivery happy path and ordinary failures, with each CRM."""

from datetime import timedelta

import pytest

from app.bootstrap import Container
from app.domain.values import CompanyId, HandoffStatus
from app.infrastructure.crm.fake_api import Fault
from tests.fakes import FakeClock
from tests.integration.conftest import (
    ACME,
    GLOBEX,
    NOW,
    DeliveryFactory,
    accept,
    crm_account,
    load,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("company_id", [ACME, GLOBEX])
async def test_delivery_creates_one_task_and_completes(
    container: Container, make_delivery: DeliveryFactory, company_id: CompanyId
) -> None:
    handoff_id = await accept(container, company_id)

    await make_delivery().deliver(handoff_id)

    handoff = await load(container, handoff_id)
    crm = crm_account(container, company_id)
    assert handoff.status is HandoffStatus.COMPLETED
    assert [task.external_id for task in crm.tasks] == [handoff.external_id]


async def test_crm_outage_is_retried_later(
    container: Container, make_delivery: DeliveryFactory, clock: FakeClock
) -> None:
    handoff_id = await accept(container, GLOBEX)
    crm_account(container, GLOBEX).inject(Fault.UNAVAILABLE)

    await make_delivery().deliver(handoff_id)
    waiting = await load(container, handoff_id)
    clock.advance(waiting.next_attempt_at - clock.now())
    await make_delivery().deliver(handoff_id)

    assert waiting.status is HandoffStatus.PENDING
    assert waiting.next_attempt_at == NOW + timedelta(seconds=10)  # the CRM's Retry-After
    assert (await load(container, handoff_id)).status is HandoffStatus.COMPLETED
    assert len(crm_account(container, GLOBEX).tasks) == 1


async def test_rejected_request_fails_without_retry(
    container: Container, make_delivery: DeliveryFactory
) -> None:
    handoff_id = await accept(container, ACME)
    crm_account(container, ACME).inject(Fault.REJECT)

    await make_delivery().deliver(handoff_id)

    handoff = await load(container, handoff_id)
    assert handoff.status is HandoffStatus.FAILED
    assert handoff.last_error == "400 Bad Request: invalid phone number"
