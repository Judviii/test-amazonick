"""Delivery: hand one callback request to the company's CRM."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from app.application.ports import Clock, CrmDirectory, CrmGateway, UnitOfWork
from app.domain.errors import LeaseLost
from app.domain.outcomes import CrmOutcome, Resolution
from app.domain.policies import DeliveryPolicy
from app.domain.values import HandoffId, Lease, Payload, WorkerId

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Attempt:
    handoff_id: HandoffId
    lease: Lease
    payload: Payload
    crm: CrmGateway

    @property
    def idempotency_key(self) -> str:
        # Stable for the whole life of the handoff, so every retry reuses it.
        return str(self.handoff_id)


class DeliveryProcess:
    """1. take a lease (short transaction)   2. call the CRM (no transaction open)
    3. record what the policy decides, only if the lease is still ours.

    A delivery message is only a hint: if the handoff is not due (duplicate,
    early or already settled), nothing happens.
    """

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        crm_directory: CrmDirectory,
        policy: DeliveryPolicy,
        clock: Clock,
        worker_id: WorkerId,
        lease_ttl: timedelta,
    ) -> None:
        self._uow_factory = uow_factory
        self._crm_directory = crm_directory
        self._policy = policy
        self._clock = clock
        self._worker_id = worker_id
        self._lease_ttl = lease_ttl

    async def deliver(self, handoff_id: HandoffId) -> Resolution | None:
        attempt = await self._start_attempt(handoff_id)
        if attempt is None:
            return None
        outcome = await attempt.crm.create_callback(attempt.payload, attempt.idempotency_key)
        return await self._record(attempt, outcome)

    async def _start_attempt(self, handoff_id: HandoffId) -> _Attempt | None:
        async with self._uow_factory() as uow:
            handoff = await uow.handoffs.get(handoff_id, for_update=True)
            if handoff is None or not handoff.is_due(self._clock.now()):
                return None
            company = await uow.companies.get(handoff.company_id)
            if company is None:
                raise LookupError(f"company {handoff.company_id} of handoff {handoff_id} is gone")
            lease = handoff.start_attempt(self._worker_id, self._clock.now(), self._lease_ttl)
            await uow.commit()
        return _Attempt(
            handoff_id, lease, handoff.payload, self._crm_directory.for_company(company)
        )

    async def _record(self, attempt: _Attempt, outcome: CrmOutcome) -> Resolution:
        async with self._uow_factory() as uow:
            handoff = await uow.handoffs.get(attempt.handoff_id, for_update=True)
            if handoff is None:
                raise LookupError(f"handoff {attempt.handoff_id} disappeared")
            resolution = self._policy.decide(
                handoff, outcome, attempt.crm.capabilities, self._clock.now()
            )
            try:
                handoff.resolve(attempt.lease, resolution, self._clock.now())
            except LeaseLost:
                logger.warning(
                    "late outcome for %s: lease %s lost, outcome %s",
                    attempt.handoff_id,
                    attempt.lease.token,
                    type(outcome).__name__,
                )
                handoff.record_late_outcome(attempt.lease, resolution, self._clock.now())
            await uow.commit()
        return resolution
