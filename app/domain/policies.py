"""Business decisions. Pure functions of their inputs: no I/O, no clock, no randomness
unless injected, so every rule here can be tested with a table of cases."""

import random
from collections.abc import Callable
from datetime import datetime, timedelta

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
    Resolution,
    RetryableFailure,
    ScheduleRetry,
)
from app.domain.values import CrmCapabilities, Payload

Jitter = Callable[[timedelta], timedelta]


def equal_jitter(delay: timedelta) -> timedelta:
    """Half of the delay is fixed, the other half random: spreads retries without
    ever retrying immediately."""
    return delay / 2 + delay / 2 * random.random()


class AdmissionPolicy:
    """A repeated event id is a replay only if it carries the same request."""

    def ensure_replay(self, existing: Handoff, incoming: Payload) -> None:
        if existing.payload.fingerprint() != incoming.fingerprint():
            raise PayloadConflict(
                f"event {existing.event_id} was already accepted with a different payload"
            )


class RetryPolicy:
    """When to try again after a failure, and when to stop."""

    def __init__(
        self,
        max_attempts: int = 8,
        base_delay: timedelta = timedelta(seconds=2),
        max_delay: timedelta = timedelta(minutes=5),
        jitter: Jitter = equal_jitter,
    ) -> None:
        self._max_attempts = max_attempts
        self._base_delay = base_delay
        self._max_delay = max_delay
        self._jitter = jitter

    def next_attempt_at(
        self, attempts: int, now: datetime, not_before: timedelta | None = None
    ) -> datetime | None:
        """Return when to retry after `attempts` attempts, or None to give up."""
        if attempts >= self._max_attempts:
            return None
        backoff = min(self._max_delay, self._base_delay * 2 ** (attempts - 1))
        delay = self._jitter(backoff)
        if not_before is not None:
            delay = max(delay, not_before)
        return now + delay


class IdempotencyWindow:
    """Whether a CRM's idempotency key still protects us against a duplicate.

    The safety margin absorbs clock skew between us and the CRM and the time a
    retry spends in the queue.
    """

    def __init__(self, safety_margin: timedelta = timedelta(hours=1)) -> None:
        self._safety_margin = safety_margin

    def covers(
        self, capabilities: CrmCapabilities, first_attempt_at: datetime | None, at: datetime
    ) -> bool:
        if first_attempt_at is None:
            return True  # nothing was sent yet, there is nothing to duplicate
        if not capabilities.supports_idempotency:
            return False
        if capabilities.idempotency_ttl is None:
            return True
        return at + self._safety_margin < first_attempt_at + capabilities.idempotency_ttl


class DeliveryPolicy:
    """What to do with a handoff after a CRM call (or a lost worker).

    The key rule: an attempt with an unknown outcome is retried automatically only
    while an idempotency key guarantees the retry cannot create a duplicate.
    Otherwise a person decides.
    """

    def __init__(self, retries: RetryPolicy, idempotency: IdempotencyWindow) -> None:
        self._retries = retries
        self._idempotency = idempotency

    def decide(
        self,
        handoff: Handoff,
        outcome: CrmOutcome,
        capabilities: CrmCapabilities,
        now: datetime,
    ) -> Resolution:
        match outcome:
            case Accepted(external_id):
                return Complete(external_id)
            case PermanentFailure(reason):
                return Fail(reason)
            case RetryableFailure(reason, retry_after):
                retry_at = self._retries.next_attempt_at(handoff.attempts, now, retry_after)
                if retry_at is None:
                    return Fail(f"{reason}; gave up after {handoff.attempts} attempts")
                return ScheduleRetry(retry_at, reason)
            case Ambiguous(reason):
                return self._after_unknown_outcome(handoff, reason, capabilities, now)

    def _after_unknown_outcome(
        self, handoff: Handoff, reason: str, capabilities: CrmCapabilities, now: datetime
    ) -> Resolution:
        retry_at = self._retries.next_attempt_at(handoff.attempts, now)
        if retry_at is None:
            return RequireReview(f"{reason}; outcome unknown after {handoff.attempts} attempts")
        if not self._idempotency.covers(capabilities, handoff.first_attempt_at, retry_at):
            return RequireReview(f"{reason}; a retry could create a duplicate in the CRM")
        return ScheduleRetry(retry_at, reason)


class RecoveryPolicy:
    """Guards operator actions that could create a duplicate in the CRM."""

    def __init__(self, idempotency: IdempotencyWindow) -> None:
        self._idempotency = idempotency

    def authorize_requeue(
        self,
        handoff: Handoff,
        capabilities: CrmCapabilities,
        confirmed_absent_in_crm: bool,
        now: datetime,
    ) -> None:
        if confirmed_absent_in_crm:
            return
        if self._idempotency.covers(capabilities, handoff.first_attempt_at, now):
            return
        raise ConfirmationRequired(
            "an earlier attempt may have reached the CRM and nothing prevents a duplicate: "
            "check the CRM, then confirm the task is absent"
        )
