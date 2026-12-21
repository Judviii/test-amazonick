from uuid import uuid4

import pytest

from app.domain.handoff import Handoff
from app.domain.values import CompanyId, EventId, HandoffId, Lease, Payload
from tests.fakes import NOW
from tests.unit.support import LEASE_TTL, WORKER, HandoffFactory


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
    lease = handoff.start_attempt(WORKER, NOW, LEASE_TTL)
    handoff.collect_events()
    return handoff, lease


@pytest.fixture
def started_handoff(started: tuple[Handoff, Lease]) -> Handoff:
    return started[0]
