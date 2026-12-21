from datetime import timedelta

import pytest

from app.domain.errors import ConfirmationRequired, PayloadConflict
from app.domain.handoff import Handoff
from app.domain.outcomes import (
    Accepted,
    Ambiguous,
    Complete,
    CrmOutcome,
    Fail,
    PermanentFailure,
    RequireReview,
    RetryableFailure,
    ScheduleRetry,
)
from app.domain.policies import (
    AdmissionPolicy,
    DeliveryPolicy,
    IdempotencyWindow,
    RecoveryPolicy,
    RetryPolicy,
)
from app.domain.values import CrmCapabilities, Payload
from tests.unit.conftest import CRM_A, CRM_B, NOW, HandoffFactory


def no_jitter(delay: timedelta) -> timedelta:
    return delay


@pytest.fixture
def retries() -> RetryPolicy:
    return RetryPolicy(
        max_attempts=3,
        base_delay=timedelta(seconds=2),
        max_delay=timedelta(seconds=5),
        jitter=no_jitter,
    )


@pytest.fixture
def idempotency() -> IdempotencyWindow:
    return IdempotencyWindow(safety_margin=timedelta(hours=1))


@pytest.fixture
def delivery(retries: RetryPolicy, idempotency: IdempotencyWindow) -> DeliveryPolicy:
    return DeliveryPolicy(retries, idempotency)


class TestAdmissionPolicy:
    def test_same_event_with_same_payload_is_a_replay(self, make_handoff: HandoffFactory) -> None:
        existing = make_handoff({"phone": "1"})

        AdmissionPolicy().ensure_replay(existing, Payload({"phone": "1"}))

    def test_same_event_with_another_payload_is_a_conflict(
        self, make_handoff: HandoffFactory
    ) -> None:
        existing = make_handoff({"phone": "1"})

        with pytest.raises(PayloadConflict):
            AdmissionPolicy().ensure_replay(existing, Payload({"phone": "2"}))


class TestRetryPolicy:
    @pytest.mark.parametrize(
        ("attempts", "delay"),
        [(1, timedelta(seconds=2)), (2, timedelta(seconds=4)), (3, None)],
    )
    def test_backs_off_exponentially_then_gives_up(
        self, retries: RetryPolicy, attempts: int, delay: timedelta | None
    ) -> None:
        expected = None if delay is None else NOW + delay
        assert retries.next_attempt_at(attempts, NOW) == expected

    def test_delay_is_capped(self) -> None:
        policy = RetryPolicy(max_attempts=10, max_delay=timedelta(seconds=5), jitter=no_jitter)

        assert policy.next_attempt_at(8, NOW) == NOW + timedelta(seconds=5)

    def test_respects_the_crm_retry_after(self, retries: RetryPolicy) -> None:
        assert retries.next_attempt_at(1, NOW, timedelta(seconds=30)) == NOW + timedelta(seconds=30)


class TestIdempotencyWindow:
    @pytest.mark.parametrize(
        ("capabilities", "first_attempt_age", "covered"),
        [
            (CRM_A, None, True),
            (CRM_A, timedelta(hours=1), True),
            (CRM_A, timedelta(hours=22, minutes=59), True),
            (CRM_A, timedelta(hours=23), False),
            (CRM_B, None, True),
            (CRM_B, timedelta(seconds=1), False),
            (CrmCapabilities(supports_idempotency=True), timedelta(days=30), True),
        ],
        ids=[
            "A-never-sent",
            "A-fresh-key",
            "A-just-inside-margin",
            "A-key-may-expire",
            "B-never-sent",
            "B-sent",
            "no-ttl-key",
        ],
    )
    def test_covers(
        self,
        idempotency: IdempotencyWindow,
        capabilities: CrmCapabilities,
        first_attempt_age: timedelta | None,
        covered: bool,
    ) -> None:
        first_attempt_at = None if first_attempt_age is None else NOW - first_attempt_age

        assert idempotency.covers(capabilities, first_attempt_at, NOW) is covered


class TestDeliveryPolicy:
    @pytest.mark.parametrize(
        ("outcome", "capabilities", "expected"),
        [
            (Accepted("crm-1"), CRM_B, Complete("crm-1")),
            (PermanentFailure("400 invalid phone"), CRM_A, Fail("400 invalid phone")),
            (RetryableFailure("503"), CRM_B, ScheduleRetry(NOW + timedelta(seconds=2), "503")),
            (Ambiguous("timeout"), CRM_A, ScheduleRetry(NOW + timedelta(seconds=2), "timeout")),
            (
                Ambiguous("timeout"),
                CRM_B,
                RequireReview("timeout; a retry could create a duplicate in the CRM"),
            ),
        ],
        ids=["accepted", "rejected", "retryable", "ambiguous-A", "ambiguous-B"],
    )
    def test_first_attempt(
        self,
        delivery: DeliveryPolicy,
        started_handoff: Handoff,
        outcome: CrmOutcome,
        capabilities: CrmCapabilities,
        expected: object,
    ) -> None:
        assert delivery.decide(started_handoff, outcome, capabilities, NOW) == expected

    def test_ambiguous_outcome_goes_to_review_once_the_key_may_expire(
        self, delivery: DeliveryPolicy, started_handoff: Handoff
    ) -> None:
        late = NOW + timedelta(hours=23)

        resolution = delivery.decide(started_handoff, Ambiguous("timeout"), CRM_A, late)

        assert isinstance(resolution, RequireReview)

    def test_exhausted_retries_fail_when_the_crm_surely_has_nothing(
        self, delivery: DeliveryPolicy, started_handoff: Handoff
    ) -> None:
        started_handoff.attempts = 3

        resolution = delivery.decide(started_handoff, RetryableFailure("503"), CRM_A, NOW)

        assert isinstance(resolution, Fail)

    def test_exhausted_retries_need_review_when_the_crm_may_have_it(
        self, delivery: DeliveryPolicy, started_handoff: Handoff
    ) -> None:
        started_handoff.attempts = 3

        resolution = delivery.decide(started_handoff, Ambiguous("timeout"), CRM_A, NOW)

        assert isinstance(resolution, RequireReview)


class TestRecoveryPolicy:
    @pytest.fixture
    def recovery(self, idempotency: IdempotencyWindow) -> RecoveryPolicy:
        return RecoveryPolicy(idempotency)

    def test_requeue_without_idempotency_needs_confirmation(
        self, recovery: RecoveryPolicy, started_handoff: Handoff
    ) -> None:
        with pytest.raises(ConfirmationRequired):
            recovery.authorize_requeue(started_handoff, CRM_B, False, NOW)

    def test_requeue_is_allowed_once_the_operator_confirms(
        self, recovery: RecoveryPolicy, started_handoff: Handoff
    ) -> None:
        recovery.authorize_requeue(started_handoff, CRM_B, True, NOW)

    def test_requeue_under_a_live_idempotency_key_needs_no_confirmation(
        self, recovery: RecoveryPolicy, started_handoff: Handoff
    ) -> None:
        recovery.authorize_requeue(started_handoff, CRM_A, False, NOW)
