"""Domain events: facts about a handoff's life, recorded in its history.

Events belong to the handoff that raised them, so they do not repeat its id;
the unit of work stores them under that handoff. Events derived from
`WorkScheduled` also mean "a worker must look at this handoff at
`available_at`": the unit of work turns them into outbox messages.
"""

from dataclasses import dataclass
from datetime import datetime

from app.domain.values import OperatorId


@dataclass(frozen=True, slots=True, kw_only=True)
class DomainEvent:
    occurred_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkScheduled(DomainEvent):
    available_at: datetime


# --- Delivery ----------------------------------------------------------------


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
    """The delivery message was lost (e.g. Redis lost data); a new one is sent."""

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
    """A worker that had lost its lease still got an answer from the CRM."""

    lease_token: int
    outcome: str


# --- Operator recovery ---------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class HandoffRequeued(WorkScheduled):
    operator_id: OperatorId
    note: str


@dataclass(frozen=True, slots=True, kw_only=True)
class HandoffResolvedManually(DomainEvent):
    operator_id: OperatorId
    note: str
    external_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class HandoffCancelled(DomainEvent):
    operator_id: OperatorId
    note: str
