from dataclasses import dataclass
from datetime import datetime, timedelta

# CRM call outcomes


@dataclass(frozen=True, slots=True)
class Accepted:
    external_id: str


@dataclass(frozen=True, slots=True)
class RetryableFailure:
    reason: str
    retry_after: timedelta | None = None


@dataclass(frozen=True, slots=True)
class Ambiguous:
    reason: str


@dataclass(frozen=True, slots=True)
class PermanentFailure:
    reason: str


CrmOutcome = Accepted | RetryableFailure | Ambiguous | PermanentFailure


# Resolutions


@dataclass(frozen=True, slots=True)
class Complete:
    external_id: str


@dataclass(frozen=True, slots=True)
class ScheduleRetry:
    at: datetime
    reason: str
    outcome_unknown: bool = False


@dataclass(frozen=True, slots=True)
class RequireReview:
    reason: str


@dataclass(frozen=True, slots=True)
class Fail:
    reason: str


Resolution = Complete | ScheduleRetry | RequireReview | Fail
