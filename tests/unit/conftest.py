from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.domain.handoff import Handoff
from app.domain.values import (
    CompanyId,
    CrmCapabilities,
    EventId,
    HandoffId,
    Lease,
    Payload,
    WorkerId,
)

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
LEASE_TTL = timedelta(seconds=60)
WORKER = WorkerId("worker-1")

CRM_A = CrmCapabilities(supports_idempotency=True, idempotency_ttl=timedelta(hours=24))
CRM_B = CrmCapabilities(supports_idempotency=False)

HandoffFactory = Callable[..., Handoff]


@pytest.fixture
def make_handoff() -> HandoffFactory:
    def make(payload: dict[str, object] | None = None) -> Handoff:
        handoff = Handoff.accept(
            handoff_id=HandoffId(uuid4()),
            company_id=CompanyId("acme"),
            event_id=EventId("evt-1"),
            payload=Payload(payload or {"phone": "+380000000000"}),
            now=NOW,
        )
        handoff.collect_events()
        return handoff

    return make


@pytest.fixture
def handoff(make_handoff: HandoffFactory) -> Handoff:
    return make_handoff()


@pytest.fixture
def started(handoff: Handoff) -> tuple[Handoff, Lease]:
    """A handoff with an attempt in flight, and the lease of that attempt."""
    lease = handoff.start_attempt(WORKER, NOW, LEASE_TTL)
    handoff.collect_events()
    return handoff, lease


@pytest.fixture
def started_handoff(started: tuple[Handoff, Lease]) -> Handoff:
    return started[0]
