# Scenario 6. Invariant: an operator reads and acts only on companies in their
# token; another company's handoff answers like a missing one (404) and a
# refused action changes nothing. Intake takes the company from the API key.

from datetime import timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient

from app.bootstrap import Container
from app.domain.values import CompanyId, HandoffId, OperatorId
from app.infrastructure.operator_tokens import OperatorTokens
from tests.integration.conftest import (
    ACME,
    API_KEYS,
    GLOBEX,
    accept,
    history,
    load,
    operator_headers,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def foreign(container: Container) -> HandoffId:
    return await accept(container, GLOBEX)


def handoff_url(company_id: CompanyId, handoff_id: HandoffId) -> str:
    return f"/v1/operator/companies/{company_id}/handoffs/{handoff_id}"


@pytest.mark.parametrize("path_company", [GLOBEX, ACME], ids=["foreign-path", "own-path"])
async def test_foreign_handoff_cannot_be_read(
    api: AsyncClient, container: Container, foreign: HandoffId, path_company: CompanyId
) -> None:
    missing = await api.get(
        handoff_url(ACME, HandoffId(uuid4())), headers=operator_headers(container, ACME)
    )

    response = await api.get(
        handoff_url(path_company, foreign), headers=operator_headers(container, ACME)
    )

    assert response.status_code == 404
    assert response.json()["error"] == missing.json()["error"] == "NotFound"


async def test_foreign_handoffs_cannot_be_listed(api: AsyncClient, container: Container) -> None:
    response = await api.get(
        f"/v1/operator/companies/{GLOBEX}/handoffs", headers=operator_headers(container, ACME)
    )

    assert response.status_code == 404


@pytest.mark.parametrize("path_company", [GLOBEX, ACME], ids=["foreign-path", "own-path"])
async def test_foreign_handoff_cannot_be_recovered(
    api: AsyncClient, container: Container, foreign: HandoffId, path_company: CompanyId
) -> None:
    before = await load(container, foreign)

    response = await api.post(
        handoff_url(path_company, foreign) + "/decisions",
        json={"expected_version": before.version, "note": "x", "decision": {"action": "cancel"}},
        headers=operator_headers(container, ACME),
    )

    assert response.status_code == 404
    assert (await load(container, foreign)).version == before.version
    assert await history(container, foreign) == ["HandoffAccepted"]


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": f"Bearer {API_KEYS[GLOBEX]}"},
        {"X-Api-Key": API_KEYS[GLOBEX]},
        {
            "Authorization": "Bearer "
            + OperatorTokens("forged-secret-that-is-long-enough-too").issue(
                OperatorId("intruder"), {GLOBEX}, timedelta(hours=1)
            )
        },
    ],
    ids=["no-token", "api-key-as-token", "api-key-header", "forged-token"],
)
async def test_operator_api_needs_a_valid_operator_token(
    api: AsyncClient, foreign: HandoffId, headers: dict[str, str]
) -> None:
    response = await api.get(handoff_url(GLOBEX, foreign), headers=headers)

    assert response.status_code == 401


async def test_intake_files_requests_under_the_key_owner(
    api: AsyncClient, container: Container
) -> None:
    response = await api.post(
        "/v1/handoffs",
        json={"event_id": "evt-x", "payload": {"company_id": GLOBEX}, "company_id": GLOBEX},
        headers={"X-Api-Key": API_KEYS[ACME]},
    )

    handoff = await load(container, HandoffId(response.json()["handoff_id"]))
    assert handoff.company_id == ACME
