"""Integration fixtures: real Postgres and Redis, started by docker compose.

Every test starts from empty tables, two companies and an empty Redis database.
"""

from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Table, func, insert, select, text

from app.application.ports import CrmDirectory
from app.application.processes.delivery import DeliveryProcess
from app.application.processes.intake import SubmitHandoff
from app.bootstrap import Container, build_container
from app.config import Settings
from app.domain.company import Company, CrmKind, DeliveryLimits
from app.domain.handoff import Handoff
from app.domain.values import CompanyId, EventId, HandoffId, OperatorId, Payload, WorkerId
from app.entrypoints.api.app import create_app
from app.infrastructure.crm.fake_api import FakeCrmApi
from app.infrastructure.db.api_keys import hash_api_key
from app.infrastructure.db.tables import companies, handoff_events
from app.infrastructure.redis.streams import stream_key
from tests.fakes import FakeClock

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

ACME = CompanyId("acme")  # CRM A: idempotency keys
GLOBEX = CompanyId("globex")  # CRM B: no idempotency
API_KEYS = {ACME: "acme-key", GLOBEX: "globex-key"}
CRM_KINDS = {ACME: CrmKind.CRM_A, GLOBEX: CrmKind.CRM_B}


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
async def container(clock: FakeClock) -> AsyncIterator[Container]:
    container = build_container(Settings(), clock)
    await _reset_state(container)
    yield container
    await container.close()


@pytest.fixture
async def api(container: Container) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=create_app(container))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


DeliveryFactory = Callable[..., DeliveryProcess]


@pytest.fixture
def make_delivery(container: Container) -> DeliveryFactory:
    """A delivery process as one worker runs it, optionally with a faulty CRM link."""

    def make(worker: str = "worker-1", crm: CrmDirectory | None = None) -> DeliveryProcess:
        return DeliveryProcess(
            container.unit_of_work,
            crm or container.crm,
            container.throttle(),
            container.delivery_policy,
            container.clock,
            WorkerId(worker),
            container.settings.lease_ttl,
        )

    return make


async def accept(
    container: Container, company_id: CompanyId = ACME, event_id: str = "evt-1"
) -> HandoffId:
    command = SubmitHandoff(company_id, EventId(event_id), Payload({"phone": "+380501234567"}))
    return (await container.intake().submit(command)).handoff_id


async def load(container: Container, handoff_id: HandoffId) -> Handoff:
    async with container.unit_of_work() as uow:
        handoff = await uow.handoffs.get(handoff_id)
    assert handoff is not None
    return handoff


async def history(container: Container, handoff_id: HandoffId) -> list[str]:
    statement = (
        select(handoff_events.c.type)
        .where(handoff_events.c.handoff_id == handoff_id)
        .order_by(handoff_events.c.id)
    )
    async with container.engine.connect() as connection:
        return list((await connection.execute(statement)).scalars())


def operator_headers(container: Container, *companies: CompanyId) -> dict[str, str]:
    token = container.operator_tokens().issue(
        OperatorId("ops-1"), set(companies), timedelta(hours=1)
    )
    return {"Authorization": f"Bearer {token}"}


def crm_account(container: Container, company_id: CompanyId) -> FakeCrmApi:
    return container.crm.account(Company(company_id, CRM_KINDS[company_id], DeliveryLimits()))


async def count_rows(container: Container, table: Table) -> int:
    async with container.engine.connect() as connection:
        return (await connection.execute(select(func.count()).select_from(table))).scalar_one()


async def streamed_handoff_ids(container: Container, company_id: CompanyId) -> list[UUID]:
    # The client decodes responses, but redis-py types them as bytes | str.
    entries = cast(
        list[tuple[str, dict[str, str]]], await container.redis.xrange(stream_key(company_id))
    )
    return [UUID(fields["handoff_id"]) for _, fields in entries]


async def _reset_state(container: Container) -> None:
    limits = DeliveryLimits()
    async with container.engine.begin() as connection:
        await connection.execute(text("TRUNCATE outbox, handoff_events, handoffs, companies"))
        await connection.execute(
            insert(companies),
            [
                {
                    "id": company_id,
                    "api_key_hash": hash_api_key(API_KEYS[company_id]),
                    "crm_kind": CRM_KINDS[company_id].value,
                    "requests_per_second": limits.requests_per_second,
                    "burst": limits.burst,
                    "max_in_flight": limits.max_in_flight,
                }
                for company_id in (ACME, GLOBEX)
            ],
        )
    await container.redis.flushdb()
