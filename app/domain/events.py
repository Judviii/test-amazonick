from dataclasses import dataclass
from datetime import datetime

from app.domain.values import OperatorId


@dataclass(frozen=True, slots=True, kw_only=True)
class DomainEvent:
    occurred_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkScheduled(DomainEvent):
    available_at: datetime


# Delivery


@dataclass(frozen=True, slots=True, kw_only=True)
class HandoffAccepted(WorkScheduled):
    pass


@dataclass(frozen=True, slots=True, kw_only=True)
class AttemptStarted(DomainEvent):
    attempt: int
    lease_token: int


@dataclass(frozen=True, slots=True, kw_only=True)
class DeliveryDeferred(WorkScheduled):
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RedeliveryRequested(WorkScheduled):
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RetryScheduled(WorkScheduled):
    attempt: int
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class HandoffCompleted(DomainEvent):
    external_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ReviewRequired(DomainEvent):
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class HandoffFailed(DomainEvent):
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class LateOutcomeObserved(DomainEvent):
    lease_token: int
    outcome: str


# Operator recovery


@dataclass(frozen=True, slots=True, kw_only=True)
class HandoffRequeued(WorkScheduled):
    operator_id: OperatorId
    note: str
    confirmed_absent_in_crm: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class HandoffResolvedManually(DomainEvent):
    operator_id: OperatorId
    note: str
    external_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class HandoffCancelled(DomainEvent):
    operator_id: OperatorId
    note: str
