"""Reconciliation: settle work whose worker disappeared."""

from collections.abc import Callable

from app.application.ports import Clock, CrmDirectory, UnitOfWork
from app.domain.outcomes import Ambiguous
from app.domain.policies import DeliveryPolicy

LOST_WORKER = Ambiguous("worker lost its lease before reporting an outcome")


class ReconciliationProcess:
    """A worker that lost its lease may or may not have reached the CRM, so its
    attempt is treated exactly like a timeout: the delivery policy decides
    between a safe retry and a human review."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        crm_directory: CrmDirectory,
        policy: DeliveryPolicy,
        clock: Clock,
        batch_size: int = 100,
    ) -> None:
        self._uow_factory = uow_factory
        self._crm_directory = crm_directory
        self._policy = policy
        self._clock = clock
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
