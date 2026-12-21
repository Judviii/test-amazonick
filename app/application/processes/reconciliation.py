"""Reconciliation: find work that stopped moving and set it in motion again."""

from collections.abc import Callable
from datetime import timedelta

from app.application.ports import Clock, CrmDirectory, DeliveryQueue, UnitOfWork
from app.domain.outcomes import Ambiguous
from app.domain.policies import DeliveryPolicy
from app.domain.values import CompanyId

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
        """A worker that lost its lease may or may not have reached the CRM, so its
        attempt is treated exactly like a timeout: the delivery policy decides
        between a safe retry and a human review."""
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
        """A pending handoff long past its time, while its company's queue is
        empty, has lost its delivery message: send a new one.

        A company whose queue still holds messages is only throttled or slow,
        not losing work, so it is left alone (no duplicate storm on a backlog).
        """
        now = self._clock.now()
        backlog: dict[CompanyId, int] = {}
        redelivered = 0
        async with self._uow_factory() as uow:
            overdue = await uow.handoffs.lock_overdue(
                now - self._lost_message_grace, self._batch_size
            )
            for handoff in overdue:
                if handoff.company_id not in backlog:
                    backlog[handoff.company_id] = await self._queue.backlog(handoff.company_id)
                if backlog[handoff.company_id] == 0:
                    handoff.request_redelivery("delivery message lost", now)
                    redelivered += 1
            await uow.commit()
        return redelivered
