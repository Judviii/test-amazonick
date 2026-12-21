"""Intake: accept a callback request exactly once per (company, event id)."""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from app.application.ports import Clock, UnitOfWork
from app.domain.handoff import Handoff
from app.domain.policies import AdmissionPolicy
from app.domain.values import CompanyId, EventId, HandoffId, Payload


@dataclass(frozen=True, slots=True)
class SubmitHandoff:
    company_id: CompanyId
    event_id: EventId
    payload: Payload


@dataclass(frozen=True, slots=True)
class IntakeReceipt:
    handoff_id: HandoffId
    is_new: bool


class IntakeProcess:
    """Persisting the handoff *is* scheduling it: the same transaction writes the
    outbox message, so an accepted request can never be left unscheduled."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        clock: Clock,
        admission: AdmissionPolicy,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._admission = admission

    async def submit(self, command: SubmitHandoff) -> IntakeReceipt:
        handoff = Handoff.accept(
            handoff_id=HandoffId(uuid4()),
            company_id=command.company_id,
            event_id=command.event_id,
            payload=command.payload,
            now=self._clock.now(),
        )
        async with self._uow_factory() as uow:
            if await uow.handoffs.add(handoff):
                await uow.commit()
                return IntakeReceipt(handoff.id, is_new=True)

            # The unique (company, event id) constraint stopped a duplicate,
            # possibly one submitted concurrently a moment ago.
            existing = await uow.handoffs.get_by_event(command.company_id, command.event_id)
            if existing is None:
                raise LookupError(f"event {command.event_id} conflicted but cannot be found")
            self._admission.ensure_replay(existing, command.payload)
            return IntakeReceipt(existing.id, is_new=False)
