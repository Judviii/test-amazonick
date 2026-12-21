# Invariant: a company's flood or slow CRM does not delay other companies, and a
# throttled handoff is postponed without spending an attempt.

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError

from app.bootstrap import Container
from app.domain.company import Company, CrmKind, DeliveryLimits
from app.domain.values import CompanyId, HandoffId, HandoffStatus, WorkerId
from app.infrastructure.db.tables import companies
from tests.fakes import FakeClock
from tests.integration.support import (
    ACME,
    GLOBEX,
    DeliveryFactory,
    accept,
    crm_account,
    history,
    load,
)

pytestmark = pytest.mark.integration


def company(
    company_id: CompanyId = ACME, rate: float = 5, burst: int = 20, in_flight: int = 5
) -> Company:
    return Company(company_id, CrmKind.CRM_A, DeliveryLimits(rate, burst, in_flight))


def any_handoff() -> HandoffId:
    return HandoffId(uuid4())


class TestThrottle:
    async def test_burst_is_allowed_then_calls_are_paced(
        self, container: Container, clock: FakeClock
    ) -> None:
        throttle = container.throttle()
        limited = company(rate=5, burst=3, in_flight=100)

        granted = [await throttle.acquire(limited, any_handoff(), clock.now()) for _ in range(3)]
        denied = await throttle.acquire(limited, any_handoff(), clock.now())
        clock.advance(timedelta(milliseconds=200))
        paced = await throttle.acquire(limited, any_handoff(), clock.now())

        assert granted == [None, None, None]
        assert denied == timedelta(milliseconds=200)
        assert paced is None

    async def test_calls_in_flight_are_capped_until_released(
        self, container: Container, clock: FakeClock
    ) -> None:
        throttle = container.throttle()
        limited = company(in_flight=2)
        first, second = any_handoff(), any_handoff()
        await throttle.acquire(limited, first, clock.now())
        await throttle.acquire(limited, second, clock.now())

        blocked = await throttle.acquire(limited, any_handoff(), clock.now())
        await throttle.release(ACME, first)
        freed = await throttle.acquire(limited, any_handoff(), clock.now())

        assert blocked is not None
        assert freed is None

    async def test_slot_of_a_crashed_worker_frees_itself(
        self, container: Container, clock: FakeClock
    ) -> None:
        throttle = container.throttle()
        limited = company(in_flight=1)
        await throttle.acquire(limited, any_handoff(), clock.now())  # worker dies, never releases

        clock.advance(container.settings.lease_ttl)

        assert await throttle.acquire(limited, any_handoff(), clock.now()) is None

    async def test_only_companies_with_capacity_are_offered(
        self, container: Container, clock: FakeClock
    ) -> None:
        throttle = container.throttle()
        await throttle.acquire(company(ACME, in_flight=1), any_handoff(), clock.now())

        ready = await throttle.with_capacity([ACME, GLOBEX], clock.now())

        assert ready == [GLOBEX]

    @pytest.mark.parametrize(
        "limits",
        [
            {"requests_per_second": 0, "burst": 20, "max_in_flight": 5},
            {"requests_per_second": 5, "burst": 0, "max_in_flight": 5},
            {"requests_per_second": 5, "burst": 20, "max_in_flight": 0},
        ],
        ids=["no-rate", "no-burst", "no-slots"],
    )
    async def test_company_limits_must_allow_some_traffic(
        self, container: Container, limits: dict[str, float]
    ) -> None:
        company_row = {"id": "initech", "api_key_hash": "x", "crm_kind": "crm_a", **limits}

        with pytest.raises(IntegrityError):
            async with container.engine.begin() as connection:
                await connection.execute(insert(companies).values(company_row))


class TestFairReading:
    async def test_each_read_takes_one_message_per_company(self, container: Container) -> None:
        for number in range(30):
            await accept(container, ACME, f"flood-{number}")
        quiet = await accept(container, GLOBEX)
        await container.dispatcher().dispatch_due()

        messages = await container.consumer(WorkerId("worker-1")).read()

        assert len(messages) == 2
        assert quiet in {message.handoff_id for message in messages}

    async def test_company_at_its_limit_is_not_read(
        self, container: Container, clock: FakeClock
    ) -> None:
        for number in range(30):
            await accept(container, ACME, f"flood-{number}")
        quiet = await accept(container, GLOBEX)
        await container.dispatcher().dispatch_due()
        throttle = container.throttle()
        for _ in range(5):  # ACME's slow CRM holds all of its slots
            await throttle.acquire(company(ACME), any_handoff(), clock.now())

        consumer = container.consumer(WorkerId("worker-1"))
        ready = await throttle.with_capacity(await consumer.active_companies(), clock.now())
        messages = await consumer.read(ready)

        assert [message.handoff_id for message in messages] == [quiet]


async def test_throttled_handoff_is_deferred_without_spending_an_attempt(
    container: Container, make_delivery: DeliveryFactory, clock: FakeClock
) -> None:
    handoff_id = await accept(container, ACME)
    throttle = container.throttle()
    for _ in range(5):
        await throttle.acquire(company(ACME), any_handoff(), clock.now())

    await make_delivery().deliver(handoff_id)

    handoff = await load(container, handoff_id)
    assert handoff.status is HandoffStatus.PENDING
    assert handoff.attempts == 0
    assert handoff.next_attempt_at == clock.now() + timedelta(seconds=1)
    assert crm_account(container, ACME).calls == 0
    assert (await history(container, handoff_id))[-1] == "DeliveryDeferred"
