import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, NewType
from uuid import UUID

HandoffId = NewType("HandoffId", UUID)
CompanyId = NewType("CompanyId", str)
EventId = NewType("EventId", str)
WorkerId = NewType("WorkerId", str)
OperatorId = NewType("OperatorId", str)


class HandoffStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class Payload:
    data: dict[str, Any]

    def fingerprint(self) -> str:
        canonical = json.dumps(self.data, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Lease:
    owner: WorkerId
    token: int
    expires_at: datetime

    def is_expired(self, now: datetime) -> bool:
        return now >= self.expires_at


@dataclass(frozen=True, slots=True)
class CrmCapabilities:
    supports_idempotency: bool
    idempotency_ttl: timedelta | None = None
