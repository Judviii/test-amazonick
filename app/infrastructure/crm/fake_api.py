"""In-memory stand-in for a CRM's remote API, with scriptable faults.

It behaves like the network would: it raises transport-level errors, and a
timeout may happen before or after the CRM created the task.
"""

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from app.application.ports import Clock


class Fault(StrEnum):
    REFUSE_CONNECTION = "refuse_connection"  # request never left our side
    UNAVAILABLE = "unavailable"  # CRM answered 503: nothing was created
    REJECT = "reject"  # CRM answered 400: the request is invalid
    TIMEOUT_BEFORE_PROCESSING = "timeout_before_processing"  # lost on the way in
    TIMEOUT_AFTER_PROCESSING = "timeout_after_processing"  # created, answer lost


class CrmUnavailable(Exception):
    def __init__(self, retry_after: timedelta | None = None) -> None:
        super().__init__("503 Service Unavailable")
        self.retry_after = retry_after


class CrmRejected(Exception):
    pass


@dataclass(frozen=True, slots=True)
class CreatedTask:
    external_id: str
    payload: dict[str, Any]
    idempotency_key: str | None
    created_at: datetime


class FakeCrmApi:
    def __init__(self, name: str, clock: Clock, idempotency_ttl: timedelta | None) -> None:
        """`idempotency_ttl=None` models a CRM without idempotency keys (CRM B)."""
        self._name = name
        self._clock = clock
        self._idempotency_ttl = idempotency_ttl
        self.tasks: list[CreatedTask] = []
        self.faults: deque[Fault] = deque()
        self.calls = 0

    def inject(self, *faults: Fault) -> None:
        """The next calls fail with these faults, in order."""
        self.faults.extend(faults)

    async def create_task(self, payload: dict[str, Any], idempotency_key: str | None) -> str:
        self.calls += 1
        fault = self.faults.popleft() if self.faults else None
        match fault:
            case Fault.REFUSE_CONNECTION:
                raise ConnectionRefusedError("connection refused")
            case Fault.UNAVAILABLE:
                raise CrmUnavailable(retry_after=timedelta(seconds=10))
            case Fault.REJECT:
                raise CrmRejected("400 Bad Request: invalid phone number")
            case Fault.TIMEOUT_BEFORE_PROCESSING:
                raise TimeoutError

        task = self._find_by_key(idempotency_key) or self._create(payload, idempotency_key)
        if fault is Fault.TIMEOUT_AFTER_PROCESSING:
            raise TimeoutError
        return task.external_id

    def _find_by_key(self, idempotency_key: str | None) -> CreatedTask | None:
        if idempotency_key is None or self._idempotency_ttl is None:
            return None
        oldest_remembered = self._clock.now() - self._idempotency_ttl
        for task in reversed(self.tasks):
            if task.idempotency_key == idempotency_key and task.created_at > oldest_remembered:
                return task
        return None

    def _create(self, payload: dict[str, Any], idempotency_key: str | None) -> CreatedTask:
        task = CreatedTask(
            external_id=f"{self._name}-{len(self.tasks) + 1}",
            payload=payload,
            idempotency_key=idempotency_key,
            created_at=self._clock.now(),
        )
        self.tasks.append(task)
        return task
