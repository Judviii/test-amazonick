"""Integration fixtures: real Postgres and Redis, started by docker compose.

Every test starts from empty tables, two companies and an empty Redis database.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Table, func, insert, select, text

from app.bootstrap import Container, build_container
from app.config import Settings
from app.domain.company import CrmKind, DeliveryLimits
from app.domain.values import CompanyId
from app.entrypoints.api.app import create_app
from app.infrastructure.db.api_keys import hash_api_key
from app.infrastructure.db.tables import companies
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
