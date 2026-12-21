"""An operator inspects a handoff and takes a controlled recovery decision.

Invariants:
- a resend that could duplicate a CRM task needs the operator's explicit
  confirmation that they checked the CRM;
- a decision applies only to the version the operator saw (no double clicks,
  no two operators acting on the same state);
- every decision is kept in the handoff's history with who and why.
"""

from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient, Response

from app.bootstrap import Container
from app.domain.values import CompanyId, HandoffId, HandoffStatus, WorkerId
from app.infrastructure.crm.fake_api import Fault
from tests.fakes import FakeClock
from tests.integration.conftest import (
    ACME,
    GLOBEX,
    DeliveryFactory,
    accept,
    crm_account,
    load,
    operator_headers,
)

pytestmark = pytest.mark.integration


async def in_review(container: Container, make_delivery: DeliveryFactory) -> HandoffId:
    """A CRM B handoff whose call timed out after the CRM created the task."""
    handoff_id = await accept(container, GLOBEX)
    crm_account(container, GLOBEX).inject(Fault.TIMEOUT_AFTER_PROCESSING)
    await make_delivery().deliver(handoff_id)
    assert (await load(container, handoff_id)).status is HandoffStatus.NEEDS_REVIEW
    return handoff_id


async def decide(
    api: AsyncClient,
    container: Container,
    company_id: CompanyId,
    handoff_id: HandoffId,
    decision: dict[str, Any],
    version: int | None = None,
) -> Response:
    if version is None:
        version = (await load(container, handoff_id)).version
    return await api.post(
        f"/v1/operator/companies/{company_id}/handoffs/{handoff_id}/decisions",
        json={"expected_version": version, "note": "checked with the client", "decision": decision},
        headers=operator_headers(container, company_id),
    )


async def operator_note(container: Container, handoff_id: HandoffId) -> dict[str, Any]:
    async with container.unit_of_work() as uow:
        entries = await uow.handoffs.history(handoff_id)
    requeued = next(entry.data for entry in entries if entry.type == "HandoffRequeued")
    return {key: requeued[key] for key in ("operator_id", "note")}


async def test_operator_sees_state_and_history(
    api: AsyncClient, container: Container, make_delivery: DeliveryFactory
) -> None:
    handoff_id = await in_review(container, make_delivery)

    response = await api.get(
        f"/v1/operator/companies/{GLOBEX}/handoffs/{handoff_id}",
        headers=operator_headers(container, GLOBEX),
    )

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "needs_review"
    assert "duplicate" in body["last_error"]
    assert [item["type"] for item in body["history"]] == [
        "HandoffAccepted",
        "AttemptStarted",
        "ReviewRequired",
    ]


async def test_operator_lists_what_needs_review(
    api: AsyncClient, container: Container, make_delivery: DeliveryFactory
) -> None:
    handoff_id = await in_review(container, make_delivery)
    await accept(container, GLOBEX, "evt-untouched")

    response = await api.get(
        f"/v1/operator/companies/{GLOBEX}/handoffs?status=needs_review",
        headers=operator_headers(container, GLOBEX),
    )

    assert [UUID(item["id"]) for item in response.json()] == [handoff_id]


async def test_resend_that_may_duplicate_needs_confirmation(
    api: AsyncClient, container: Container, make_delivery: DeliveryFactory
) -> None:
    handoff_id = await in_review(container, make_delivery)

    refused = await decide(api, container, GLOBEX, handoff_id, {"action": "requeue"})
    confirmed = await decide(
        api,
        container,
        GLOBEX,
        handoff_id,
        {"action": "requeue", "confirmed_absent_in_crm": True},
    )

    assert refused.status_code == 422
    assert refused.json()["error"] == "ConfirmationRequired"
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "pending"
    assert await operator_note(container, handoff_id) == {
        "operator_id": "ops-1",
        "note": "checked with the client",
    }


async def test_resend_under_a_live_idempotency_key_needs_no_confirmation(
    api: AsyncClient, container: Container, make_delivery: DeliveryFactory
) -> None:
    handoff_id = await accept(container, ACME)
    crm_account(container, ACME).inject(Fault.REJECT)
    await make_delivery().deliver(handoff_id)

    response = await decide(api, container, ACME, handoff_id, {"action": "requeue"})

    assert response.status_code == 200
    assert response.json()["status"] == "pending"


async def test_second_click_on_a_stale_version_is_rejected(
    api: AsyncClient, container: Container, make_delivery: DeliveryFactory
) -> None:
    handoff_id = await in_review(container, make_delivery)
    seen = (await load(container, handoff_id)).version
    resolve = {"action": "resolve", "external_id": "crm_b-globex-1"}

    first = await decide(api, container, GLOBEX, handoff_id, resolve, version=seen)
    second = await decide(api, container, GLOBEX, handoff_id, {"action": "cancel"}, version=seen)

    assert first.status_code == 200
    assert first.json()["external_id"] == "crm_b-globex-1"
    assert second.status_code == 409
    assert (await load(container, handoff_id)).status is HandoffStatus.COMPLETED


async def test_attempt_in_flight_cannot_be_cancelled(
    api: AsyncClient, container: Container, clock: FakeClock
) -> None:
    handoff_id = await accept(container, ACME)
    async with container.unit_of_work() as uow:
        handoff = await uow.handoffs.get(handoff_id, for_update=True)
        assert handoff is not None
        handoff.start_attempt(WorkerId("worker-1"), clock.now(), container.settings.lease_ttl)
        await uow.commit()

    response = await decide(api, container, ACME, handoff_id, {"action": "cancel"})

    assert response.status_code == 409
    assert (await load(container, handoff_id)).status is HandoffStatus.IN_PROGRESS
