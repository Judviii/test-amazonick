from collections.abc import Callable
from datetime import timedelta
from uuid import uuid4

import pytest

from app.domain import events
from app.domain.errors import InvalidTransition, LeaseLost, NotDue, VersionConflict
from app.domain.handoff import Handoff
from app.domain.outcomes import Complete, RequireReview, ScheduleRetry
from app.domain.values import (
    CompanyId,
    EventId,
    HandoffId,
    HandoffStatus,
    Lease,
    OperatorId,
    Payload,
)
from tests.fakes import NOW
from tests.unit.support import LEASE_TTL, WORKER

OPERATOR = OperatorId("ops-1")


class TestIntake:
    def test_accepted_handoff_is_pending_and_scheduled_now(self) -> None:
        handoff = Handoff.accept(
            handoff_id=HandoffId(uuid4()),
            company_id=CompanyId("acme"),
            event_id=EventId("evt-1"),
            payload=Payload({"phone": "+380000000000"}),
            now=NOW,
        )

        assert handoff.status is HandoffStatus.PENDING
        assert handoff.collect_events() == [
            events.HandoffAccepted(occurred_at=NOW, available_at=NOW)
        ]


class TestAttempts:
    def test_start_attempt_takes_a_lease_with_a_new_fencing_token(self, handoff: Handoff) -> None:
        lease = handoff.start_attempt(WORKER, NOW, LEASE_TTL)

        assert handoff.status is HandoffStatus.IN_PROGRESS
        assert lease == Lease(owner=WORKER, token=1, expires_at=NOW + LEASE_TTL)
        assert handoff.attempts == 1
        assert handoff.first_attempt_at == NOW

    def test_second_delivery_of_the_same_message_cannot_start_another_attempt(
        self, started: tuple[Handoff, Lease]
    ) -> None:
        handoff, _ = started

        with pytest.raises(InvalidTransition):
            handoff.start_attempt(WORKER, NOW, LEASE_TTL)

    def test_attempt_cannot_start_before_its_scheduled_time(
        self, started: tuple[Handoff, Lease]
    ) -> None:
        handoff, lease = started
        handoff.resolve(lease, ScheduleRetry(NOW + timedelta(minutes=1), "503"), NOW)

        with pytest.raises(NotDue):
            handoff.start_attempt(WORKER, NOW, LEASE_TTL)

    def test_retry_keeps_the_time_of_the_first_attempt(
        self, started: tuple[Handoff, Lease]
    ) -> None:
        handoff, lease = started
        later = NOW + timedelta(minutes=5)
        handoff.resolve(lease, ScheduleRetry(later, "503"), NOW)

        handoff.start_attempt(WORKER, later, LEASE_TTL)

        assert handoff.first_attempt_at == NOW
        assert handoff.lease_token == 2

    def test_completion_records_the_crm_id(self, started: tuple[Handoff, Lease]) -> None:
        handoff, lease = started

        handoff.resolve(lease, Complete("crm-42"), NOW)

        assert handoff.status is HandoffStatus.COMPLETED
        assert handoff.external_id == "crm-42"
        assert handoff.lease is None

    def test_unknown_outcome_is_remembered_across_retries(
        self, started: tuple[Handoff, Lease]
    ) -> None:
        handoff, lease = started
        handoff.resolve(lease, ScheduleRetry(NOW, "timeout", outcome_unknown=True), NOW)
        lease = handoff.start_attempt(WORKER, NOW, LEASE_TTL)

        handoff.resolve(lease, ScheduleRetry(NOW, "503"), NOW)

        assert handoff.outcome_unknown

    def test_pending_handoff_can_be_held_for_review(self, handoff: Handoff) -> None:
        handoff.hold_for_review(RequireReview("key may be gone"), NOW)

        assert handoff.status is HandoffStatus.NEEDS_REVIEW
        assert handoff.last_error == "key may be gone"

    def test_defer_postpones_without_spending_an_attempt(self, handoff: Handoff) -> None:
        until = NOW + timedelta(seconds=3)

        handoff.defer(until, "rate limited", NOW)

        assert handoff.next_attempt_at == until
        assert handoff.attempts == 0
        assert isinstance(handoff.collect_events()[0], events.DeliveryDeferred)

    def test_defer_never_brings_a_handoff_forward(self, handoff: Handoff) -> None:
        handoff.defer(NOW + timedelta(minutes=5), "rate limited", NOW)
        handoff.collect_events()

        handoff.defer(NOW + timedelta(seconds=1), "rate limited", NOW)

        assert handoff.next_attempt_at == NOW + timedelta(minutes=5)
        assert handoff.collect_events() == []


class TestFencing:
    def test_stale_lease_cannot_resolve_a_newer_attempt(
        self, started: tuple[Handoff, Lease]
    ) -> None:
        handoff, stale = started
        expired = NOW + LEASE_TTL
        handoff.resolve_expired_lease(ScheduleRetry(expired, "lease expired"), expired)
        handoff.start_attempt(WORKER, expired, LEASE_TTL)

        with pytest.raises(LeaseLost):
            handoff.resolve(stale, Complete("crm-1"), expired)

    def test_active_lease_cannot_be_recovered(self, started: tuple[Handoff, Lease]) -> None:
        handoff, _ = started

        with pytest.raises(InvalidTransition):
            handoff.resolve_expired_lease(RequireReview("lease expired"), NOW)

    def test_late_confirmation_settles_a_handoff_waiting_for_review(
        self, started: tuple[Handoff, Lease]
    ) -> None:
        handoff, stale = started
        expired = NOW + LEASE_TTL
        handoff.resolve_expired_lease(RequireReview("lease expired"), expired)

        handoff.record_late_outcome(stale, Complete("crm-7"), expired)

        assert handoff.status is HandoffStatus.COMPLETED
        assert handoff.external_id == "crm-7"

    def test_late_outcome_never_overrides_a_newer_attempt(
        self, started: tuple[Handoff, Lease]
    ) -> None:
        handoff, stale = started
        expired = NOW + LEASE_TTL
        handoff.resolve_expired_lease(ScheduleRetry(expired, "lease expired"), expired)
        fresh = handoff.start_attempt(WORKER, expired, LEASE_TTL)

        handoff.record_late_outcome(stale, Complete("crm-7"), expired)

        assert handoff.status is HandoffStatus.IN_PROGRESS
        assert handoff.lease == fresh
        assert isinstance(handoff.pending_events[-1], events.LateOutcomeObserved)


OperatorAction = Callable[[Handoff], None]


class TestOperatorActions:
    def test_requeue_gives_a_fresh_retry_budget(self, started: tuple[Handoff, Lease]) -> None:
        handoff, lease = started
        handoff.resolve(lease, RequireReview("timeout"), NOW)

        handoff.requeue(OPERATOR, "checked CRM", handoff.version, NOW)

        assert handoff.status is HandoffStatus.PENDING
        assert handoff.attempts == 0
        assert handoff.first_attempt_at == NOW

    def test_confirmed_resend_clears_the_doubt(self, started: tuple[Handoff, Lease]) -> None:
        handoff, lease = started
        handoff.resolve(lease, RequireReview("timeout"), NOW)
        assert handoff.outcome_unknown

        handoff.requeue(OPERATOR, "not in CRM", handoff.version, NOW, confirmed_absent_in_crm=True)

        assert not handoff.outcome_unknown

    def test_action_on_a_stale_version_is_rejected(self, started: tuple[Handoff, Lease]) -> None:
        handoff, lease = started
        handoff.resolve(lease, RequireReview("timeout"), NOW)
        seen_version = handoff.version
        handoff.requeue(OPERATOR, "first click", seen_version, NOW)

        with pytest.raises(VersionConflict):
            handoff.requeue(OPERATOR, "second click", seen_version, NOW)

    @pytest.mark.parametrize(
        "action",
        [
            lambda h: h.requeue(OPERATOR, "", h.version, NOW),
            lambda h: h.resolve_manually(OPERATOR, "crm-1", "", h.version, NOW),
            lambda h: h.cancel(OPERATOR, "", h.version, NOW),
        ],
        ids=["requeue", "resolve", "cancel"],
    )
    def test_operator_cannot_touch_an_attempt_in_flight(
        self, started: tuple[Handoff, Lease], action: OperatorAction
    ) -> None:
        handoff, _ = started

        with pytest.raises(InvalidTransition):
            action(handoff)

    def test_manual_resolution_completes_with_the_crm_id(
        self, started: tuple[Handoff, Lease]
    ) -> None:
        handoff, lease = started
        handoff.resolve(lease, RequireReview("timeout"), NOW)

        handoff.resolve_manually(OPERATOR, "crm-99", "found it in CRM", handoff.version, NOW)

        assert handoff.status is HandoffStatus.COMPLETED
        assert handoff.external_id == "crm-99"
