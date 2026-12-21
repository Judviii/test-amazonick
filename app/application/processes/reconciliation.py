from collections.abc import Callable
from datetime import timedelta

from app.application.ports import Clock, CrmDirectory, DeliveryQueue, UnitOfWork
from app.domain.outcomes import Ambiguous
from app.domain.policies import DeliveryPolicy

LOST_WORKER = Ambiguous("worker lost its lease before reporting an outcome")


class ReconciliationProcess:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        crm_directory: CrmDirectory,
        queue: DeliveryQueue,
        policy: DeliveryPolicy,
        clock: Clock,
        lost_message_grace: timedelta = timedelta(minutes=5),
        batch_size: int = 100,
    ) -> None:
        self._uow_factory = uow_factory
        self._crm_directory = crm_directory
        self._queue = queue
        self._policy = policy
        self._clock = clock
        self._lost_message_grace = lost_message_grace
        self._batch_size = batch_size

    async def recover_expired_leases(self) -> int:
        now = self._clock.now()
        async with self._uow_factory() as uow:
            expired = await uow.handoffs.lock_expired_leases(now, self._batch_size)
            for handoff in expired:
                company = await uow.companies.get(handoff.company_id)
                if company is None:
                    raise LookupError(f"company {handoff.company_id} is gone")
                capabilities = self._crm_directory.for_company(company).capabilities
                resolution = self._policy.decide(handoff, LOST_WORKER, capabilities, now)
                handoff.resolve_expired_lease(resolution, now)
            await uow.commit()
        return len(expired)

    async def redeliver_lost_messages(self) -> int:
        now = self._clock.now()
        due_before = now - self._lost_message_grace
        async with self._uow_factory() as uow:
            # Overdue work of a company whose stream still has messages is a backlog,
            # not a loss. Picking companies first keeps one company's backlog from
            # filling the batch and hiding other companies' lost messages.
            candidates = await uow.handoffs.companies_with_overdue(due_before)
            backlogs = await self._queue.backlogs(candidates)
            stalled = [company for company in candidates if backlogs[company] == 0]
            overdue = await uow.handoffs.lock_overdue(stalled, due_before, self._batch_size)
            for handoff in overdue:
                handoff.request_redelivery("delivery message lost", now)
            await uow.commit()
        return len(overdue)
