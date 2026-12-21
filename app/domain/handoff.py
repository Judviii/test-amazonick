from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.domain import events
from app.domain.errors import InvalidTransition, LeaseLost, NotDue, VersionConflict
from app.domain.outcomes import Complete, Fail, RequireReview, Resolution, ScheduleRetry
from app.domain.values import (
    CompanyId,
    EventId,
    HandoffId,
    HandoffStatus,
    Lease,
    OperatorId,
    Payload,
    WorkerId,
)


@dataclass(kw_only=True, eq=False)
class Handoff:
    id: HandoffId
    company_id: CompanyId
    event_id: EventId
    payload: Payload
    status: HandoffStatus
    next_attempt_at: datetime
    created_at: datetime
    updated_at: datetime
    attempts: int = 0
    lease_token: int = 0
    lease: Lease | None = None
    first_attempt_at: datetime | None = None
    external_id: str | None = None
    last_error: str | None = None
    outcome_unknown: bool = False
    version: int = 1
    pending_events: list[events.DomainEvent] = field(default_factory=list, repr=False)

    @classmethod
    def accept(
        cls,
        *,
        handoff_id: HandoffId,
        company_id: CompanyId,
        event_id: EventId,
        payload: Payload,
        now: datetime,
    ) -> "Handoff":
        handoff = cls(
            id=handoff_id,
            company_id=company_id,
            event_id=event_id,
            payload=payload,
            status=HandoffStatus.PENDING,
            next_attempt_at=now,
            created_at=now,
            updated_at=now,
        )
        handoff._record(events.HandoffAccepted(occurred_at=now, available_at=now))
        return handoff

    def is_due(self, now: datetime) -> bool:
        return self.status is HandoffStatus.PENDING and self.next_attempt_at <= now

    def start_attempt(self, worker_id: WorkerId, now: datetime, lease_ttl: timedelta) -> Lease:
        self._require("start an attempt on", HandoffStatus.PENDING)
        if now < self.next_attempt_at:
            raise NotDue(f"next attempt is scheduled for {self.next_attempt_at.isoformat()}")

        self.attempts += 1
        self.lease_token += 1
        self.first_attempt_at = self.first_attempt_at or now
        lease = Lease(owner=worker_id, token=self.lease_token, expires_at=now + lease_ttl)
        self._move_to(HandoffStatus.IN_PROGRESS, now)
        self.lease = lease
        self._record(
            events.AttemptStarted(occurred_at=now, attempt=self.attempts, lease_token=lease.token)
        )
        return lease

    def defer(self, until: datetime, reason: str, now: datetime) -> None:
        self._require("defer", HandoffStatus.PENDING)
        if until <= self.next_attempt_at:
            return  # already postponed at least this long
        self.next_attempt_at = until
        self._move_to(HandoffStatus.PENDING, now)
        self._record(events.DeliveryDeferred(occurred_at=now, available_at=until, reason=reason))

    def hold_for_review(self, review: RequireReview, now: datetime) -> None:
        self._require("hold for review", HandoffStatus.PENDING)
        self._hold_for_review(review.reason, now)

    def request_redelivery(self, reason: str, now: datetime) -> None:
        self._require("redeliver", HandoffStatus.PENDING)
        self._record(events.RedeliveryRequested(occurred_at=now, available_at=now, reason=reason))

    def resolve(self, lease: Lease, resolution: Resolution, now: datetime) -> None:
        if self.status is not HandoffStatus.IN_PROGRESS or self.lease != lease:
            raise LeaseLost(f"lease {lease.token} no longer owns handoff {self.id}")
        self._apply(resolution, now)

    def resolve_expired_lease(self, resolution: Resolution, now: datetime) -> None:
        self._require("recover an expired lease on", HandoffStatus.IN_PROGRESS)
        if self.lease is None or not self.lease.is_expired(now):
            raise InvalidTransition("recover an active lease on", self.status)
        self._apply(resolution, now)

    def record_late_outcome(self, lease: Lease, resolution: Resolution, now: datetime) -> None:
        self._record(
            events.LateOutcomeObserved(
                occurred_at=now, lease_token=lease.token, outcome=type(resolution).__name__
            )
        )
        if isinstance(resolution, Complete) and self.status in (
            HandoffStatus.PENDING,
            HandoffStatus.NEEDS_REVIEW,
        ):
            self._complete(resolution.external_id, now)

    def requeue(
        self,
        operator_id: OperatorId,
        note: str,
        expected_version: int,
        now: datetime,
        *,
        confirmed_absent_in_crm: bool = False,
    ) -> None:
        self._ensure_version(expected_version)
        self._require("requeue", HandoffStatus.NEEDS_REVIEW, HandoffStatus.FAILED)
        self.attempts = 0  # a fresh retry budget; first_attempt_at is kept for the key's age
        self.next_attempt_at = now
        if confirmed_absent_in_crm:
            self.outcome_unknown = False
        self._move_to(HandoffStatus.PENDING, now)
        self._record(
            events.HandoffRequeued(
                occurred_at=now,
                available_at=now,
                operator_id=operator_id,
                note=note,
                confirmed_absent_in_crm=confirmed_absent_in_crm,
            )
        )

    def resolve_manually(
        self,
        operator_id: OperatorId,
        external_id: str,
        note: str,
        expected_version: int,
        now: datetime,
    ) -> None:
        self._ensure_version(expected_version)
        self._require("resolve", HandoffStatus.NEEDS_REVIEW, HandoffStatus.FAILED)
        self.external_id = external_id
        self._move_to(HandoffStatus.COMPLETED, now)
        self._record(
            events.HandoffResolvedManually(
                occurred_at=now, operator_id=operator_id, note=note, external_id=external_id
            )
        )

    def cancel(
        self, operator_id: OperatorId, note: str, expected_version: int, now: datetime
    ) -> None:
        self._ensure_version(expected_version)
        self._require(
            "cancel", HandoffStatus.PENDING, HandoffStatus.NEEDS_REVIEW, HandoffStatus.FAILED
        )
        self._move_to(HandoffStatus.CANCELLED, now)
        self._record(events.HandoffCancelled(occurred_at=now, operator_id=operator_id, note=note))

    def collect_events(self) -> list[events.DomainEvent]:
        collected, self.pending_events = self.pending_events, []
        return collected

    def _apply(self, resolution: Resolution, now: datetime) -> None:
        match resolution:
            case Complete(external_id):
                self._complete(external_id, now)
            case ScheduleRetry(at, reason, outcome_unknown):
                self.next_attempt_at = at
                self.last_error = reason
                self.outcome_unknown = self.outcome_unknown or outcome_unknown
                self._move_to(HandoffStatus.PENDING, now)
                self._record(
                    events.RetryScheduled(
                        occurred_at=now, available_at=at, attempt=self.attempts, reason=reason
                    )
                )
            case RequireReview(reason):
                self._hold_for_review(reason, now)
            case Fail(reason):
                self.last_error = reason
                self._move_to(HandoffStatus.FAILED, now)
                self._record(events.HandoffFailed(occurred_at=now, reason=reason))

    def _hold_for_review(self, reason: str, now: datetime) -> None:
        self.last_error = reason
        self.outcome_unknown = True
        self._move_to(HandoffStatus.NEEDS_REVIEW, now)
        self._record(events.ReviewRequired(occurred_at=now, reason=reason))

    def _complete(self, external_id: str, now: datetime) -> None:
        self.external_id = external_id
        self.last_error = None
        self._move_to(HandoffStatus.COMPLETED, now)
        self._record(events.HandoffCompleted(occurred_at=now, external_id=external_id))

    def _move_to(self, status: HandoffStatus, now: datetime) -> None:
        self.status = status
        self.lease = None
        self.updated_at = now
        self.version += 1

    def _require(self, action: str, *allowed: HandoffStatus) -> None:
        if self.status not in allowed:
            raise InvalidTransition(action, self.status)

    def _ensure_version(self, expected: int) -> None:
        if self.version != expected:
            raise VersionConflict(f"handoff {self.id} is at version {self.version}, not {expected}")

    def _record(self, event: events.DomainEvent) -> None:
        self.pending_events.append(event)
