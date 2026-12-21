from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert, text

from app.application.ports import CrmDirectory
from app.application.processes.delivery import DeliveryProcess
from app.bootstrap import Container, build_container
from app.config import Settings
from app.domain.company import DeliveryLimits
from app.domain.values import WorkerId
from app.entrypoints.api.app import create_app
from app.infrastructure.db.api_keys import hash_api_key
from app.infrastructure.db.tables import companies
from tests.fakes import FakeClock
from tests.integration.support import ACME, API_KEYS, CRM_KINDS, GLOBEX, DeliveryFactory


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


@pytest.fixture
def make_delivery(container: Container) -> DeliveryFactory:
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
