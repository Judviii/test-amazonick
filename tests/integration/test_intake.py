# Scenario 1. Invariant: one (company, event id) gives exactly one handoff and one
# outbox message, and every concurrent submitter gets the same handoff id.

import asyncio

import pytest
from httpx import AsyncClient, Response

from app.application.processes.intake import SubmitHandoff
from app.bootstrap import Container
from app.domain.values import EventId, Payload
from app.infrastructure.db.tables import handoffs, outbox
from tests.integration.support import ACME, API_KEYS, GLOBEX, count_rows

pytestmark = pytest.mark.integration

PAYLOAD = {"customer": "Olena", "phone": "+380501234567"}


async def test_concurrent_duplicates_create_exactly_one_handoff(container: Container) -> None:
    command = SubmitHandoff(ACME, EventId("evt-1"), Payload(PAYLOAD))

    receipts = await asyncio.gather(*(container.intake().submit(command) for _ in range(20)))

    assert len({receipt.handoff_id for receipt in receipts}) == 1
    assert sum(receipt.is_new for receipt in receipts) == 1
    assert await count_rows(container, handoffs) == 1
    assert await count_rows(container, outbox) == 1


async def test_same_event_id_is_independent_per_company(container: Container) -> None:
    for company_id in (ACME, GLOBEX):
        await container.intake().submit(
            SubmitHandoff(company_id, EventId("evt-1"), Payload(PAYLOAD))
        )

    assert await count_rows(container, handoffs) == 2


class TestIntakeApi:
    async def test_new_event_is_accepted(self, api: AsyncClient) -> None:
        response = await self._submit(api, "evt-1", PAYLOAD)

        assert response.status_code == 202
        assert response.json()["duplicate"] is False

    async def test_replay_returns_the_original_handoff(self, api: AsyncClient) -> None:
        first = await self._submit(api, "evt-1", PAYLOAD)
        replay = await self._submit(api, "evt-1", PAYLOAD)

        assert replay.status_code == 200
        assert replay.json() == {"handoff_id": first.json()["handoff_id"], "duplicate": True}

    async def test_reusing_an_event_id_for_another_request_is_a_conflict(
        self, api: AsyncClient
    ) -> None:
        await self._submit(api, "evt-1", PAYLOAD)

        response = await self._submit(api, "evt-1", {**PAYLOAD, "phone": "+380000000000"})

        assert response.status_code == 409

    async def test_oversized_payload_is_rejected(self, api: AsyncClient) -> None:
        response = await self._submit(api, "evt-1", {"notes": "x" * 20_000})

        assert response.status_code == 422

    async def test_unknown_api_key_is_rejected(self, api: AsyncClient) -> None:
        response = await api.post(
            "/v1/handoffs",
            json={"event_id": "evt-1", "payload": PAYLOAD},
            headers={"X-Api-Key": "stolen"},
        )

        assert response.status_code == 401

    @staticmethod
    async def _submit(api: AsyncClient, event_id: str, payload: dict[str, str]) -> Response:
        return await api.post(
            "/v1/handoffs",
            json={"event_id": event_id, "payload": payload},
            headers={"X-Api-Key": API_KEYS[ACME]},
        )
