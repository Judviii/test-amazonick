"""The adapter must call an error "retryable" only when the CRM surely did nothing."""

from datetime import timedelta

import pytest

from app.domain.outcomes import (
    Accepted,
    Ambiguous,
    CrmOutcome,
    PermanentFailure,
    RetryableFailure,
)
from app.domain.values import Payload
from app.infrastructure.crm.adapter import CrmAdapter
from app.infrastructure.crm.fake_api import FakeCrmApi, Fault
from tests.fakes import FakeClock
from tests.unit.conftest import CRM_A, CRM_B, NOW

PAYLOAD = Payload({"phone": "+380501234567"})
TIMEOUT = timedelta(seconds=10)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def crm_a(clock: FakeClock) -> FakeCrmApi:
    return FakeCrmApi("a", clock, idempotency_ttl=timedelta(hours=24))


@pytest.fixture
def crm_b(clock: FakeClock) -> FakeCrmApi:
    return FakeCrmApi("b", clock, idempotency_ttl=None)


@pytest.mark.parametrize(
    ("fault", "expected_type", "created"),
    [
        (None, Accepted, 1),
        (Fault.REFUSE_CONNECTION, RetryableFailure, 0),
        (Fault.UNAVAILABLE, RetryableFailure, 0),
        (Fault.REJECT, PermanentFailure, 0),
        (Fault.TIMEOUT_BEFORE_PROCESSING, Ambiguous, 0),
        (Fault.TIMEOUT_AFTER_PROCESSING, Ambiguous, 1),
    ],
)
async def test_transport_errors_map_to_outcomes(
    crm_b: FakeCrmApi, fault: Fault | None, expected_type: type[CrmOutcome], created: int
) -> None:
    if fault:
        crm_b.inject(fault)

    outcome = await CrmAdapter(crm_b, CRM_B, TIMEOUT).create_callback(PAYLOAD, "key-1")

    assert isinstance(outcome, expected_type)
    # Both timeouts look the same to us; only the CRM knows whether it acted.
    assert len(crm_b.tasks) == created


async def test_crm_a_returns_the_same_task_for_a_repeated_key(crm_a: FakeCrmApi) -> None:
    adapter = CrmAdapter(crm_a, CRM_A, TIMEOUT)
    crm_a.inject(Fault.TIMEOUT_AFTER_PROCESSING)

    first = await adapter.create_callback(PAYLOAD, "key-1")
    retry = await adapter.create_callback(PAYLOAD, "key-1")

    assert isinstance(first, Ambiguous)
    assert retry == Accepted(crm_a.tasks[0].external_id)
    assert len(crm_a.tasks) == 1


async def test_crm_a_forgets_keys_after_their_ttl(crm_a: FakeCrmApi, clock: FakeClock) -> None:
    adapter = CrmAdapter(crm_a, CRM_A, TIMEOUT)
    await adapter.create_callback(PAYLOAD, "key-1")

    clock.advance(timedelta(hours=25))
    await adapter.create_callback(PAYLOAD, "key-1")

    assert len(crm_a.tasks) == 2


async def test_crm_b_creates_a_duplicate_on_every_retry(crm_b: FakeCrmApi) -> None:
    adapter = CrmAdapter(crm_b, CRM_B, TIMEOUT)

    await adapter.create_callback(PAYLOAD, "key-1")
    await adapter.create_callback(PAYLOAD, "key-1")

    assert len(crm_b.tasks) == 2
