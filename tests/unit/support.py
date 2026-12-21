from datetime import timedelta
from typing import Protocol

from app.domain.handoff import Handoff
from app.domain.values import CrmCapabilities, WorkerId

LEASE_TTL = timedelta(seconds=60)
WORKER = WorkerId("worker-1")

CRM_A = CrmCapabilities(supports_idempotency=True, idempotency_ttl=timedelta(hours=24))
CRM_B = CrmCapabilities(supports_idempotency=False)


class HandoffFactory(Protocol):
    def __call__(self, payload: dict[str, object] | None = None) -> Handoff: ...
