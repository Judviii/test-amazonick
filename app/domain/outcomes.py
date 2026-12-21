"""What happened when we called a CRM, and what we decided to do about it."""

from dataclasses import dataclass
from datetime import datetime, timedelta

# --- CRM call outcomes: facts reported by a CRM adapter -----------------------


@dataclass(frozen=True, slots=True)
class Accepted:
    """The CRM created the callback task."""

    external_id: str


@dataclass(frozen=True, slots=True)
class RetryableFailure:
    """The CRM certainly did not create the task, and a later call may succeed."""

    reason: str
    retry_after: timedelta | None = None


@dataclass(frozen=True, slots=True)
class Ambiguous:
    """We cannot tell whether the CRM created the task (e.g. a timeout)."""

    reason: str


@dataclass(frozen=True, slots=True)
class PermanentFailure:
    """The CRM rejected the request; repeating it will not help."""

    reason: str


CrmOutcome = Accepted | RetryableFailure | Ambiguous | PermanentFailure


# --- Resolutions: decisions taken by domain policies --------------------------


@dataclass(frozen=True, slots=True)
class Complete:
    external_id: str


@dataclass(frozen=True, slots=True)
class ScheduleRetry:
    at: datetime
    reason: str


@dataclass(frozen=True, slots=True)
class RequireReview:
    reason: str


@dataclass(frozen=True, slots=True)
class Fail:
    reason: str


Resolution = Complete | ScheduleRetry | RequireReview | Fail
