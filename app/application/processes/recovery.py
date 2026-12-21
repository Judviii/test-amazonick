"""Operator recovery: inspect a handoff and take a controlled decision about it."""

from collections.abc import Callable
from dataclasses import dataclass

from app.application.errors import NotFound
from app.application.ports import Clock, CrmDirectory, HistoryEntry, UnitOfWork
from app.domain.handoff import Handoff
from app.domain.policies import RecoveryPolicy
from app.domain.values import CompanyId, HandoffId, HandoffStatus, OperatorId


@dataclass(frozen=True, slots=True)
class Operator:
    id: OperatorId
    companies: frozenset[CompanyId]

    def can_access(self, company_id: CompanyId) -> bool:
        return company_id in self.companies


@dataclass(frozen=True, slots=True)
class Target:
    """Which handoff, and the version the operator was looking at."""

    company_id: CompanyId
    handoff_id: HandoffId
    expected_version: int


@dataclass(frozen=True, slots=True)
class Requeue:
    confirmed_absent_in_crm: bool = False


@dataclass(frozen=True, slots=True)
class ResolveManually:
    external_id: str


@dataclass(frozen=True, slots=True)
class Cancel:
    pass


Decision = Requeue | ResolveManually | Cancel


@dataclass(frozen=True, slots=True)
class HandoffReport:
    handoff: Handoff
    history: list[HistoryEntry]


class RecoveryProcess:
    """Every read and every decision is scoped to the operator's companies, and
    every decision is checked against the version the operator saw, so two
    operators (or one double click) cannot both act on the same state."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        crm_directory: CrmDirectory,
        policy: RecoveryPolicy,
        clock: Clock,
    ) -> None:
        self._uow_factory = uow_factory
        self._crm_directory = crm_directory
        self._policy = policy
        self._clock = clock

    async def inspect(
        self, operator: Operator, company_id: CompanyId, handoff_id: HandoffId
    ) -> HandoffReport:
        async with self._uow_factory() as uow:
            handoff = await self._load(uow, operator, company_id, handoff_id)
            return HandoffReport(handoff, await uow.handoffs.history(handoff_id))

    async def find(
        self, operator: Operator, company_id: CompanyId, status: HandoffStatus, limit: int
    ) -> list[Handoff]:
        if not operator.can_access(company_id):
            raise NotFound(f"company {company_id} not found")
        async with self._uow_factory() as uow:
            return await uow.handoffs.list_by_status(company_id, status, limit)

    async def decide(
        self, operator: Operator, target: Target, decision: Decision, note: str
    ) -> Handoff:
        async with self._uow_factory() as uow:
            handoff = await self._load(
                uow, operator, target.company_id, target.handoff_id, for_update=True
            )
            now = self._clock.now()
            match decision:
                case Requeue(confirmed_absent_in_crm):
                    company = await uow.companies.get(handoff.company_id)
                    if company is None:
                        raise NotFound(f"company {handoff.company_id} not found")
                    capabilities = self._crm_directory.for_company(company).capabilities
                    self._policy.authorize_requeue(
                        handoff, capabilities, confirmed_absent_in_crm, now
                    )
                    handoff.requeue(operator.id, note, target.expected_version, now)
                case ResolveManually(external_id):
                    handoff.resolve_manually(
                        operator.id, external_id, note, target.expected_version, now
                    )
                case Cancel():
                    handoff.cancel(operator.id, note, target.expected_version, now)
            await uow.commit()
        return handoff

    @staticmethod
    async def _load(
        uow: UnitOfWork,
        operator: Operator,
        company_id: CompanyId,
        handoff_id: HandoffId,
        *,
        for_update: bool = False,
    ) -> Handoff:
        handoff = None
        if operator.can_access(company_id):
            handoff = await uow.handoffs.get(handoff_id, for_update=for_update)
        if handoff is None or handoff.company_id != company_id:
            raise NotFound(f"handoff {handoff_id} not found")
        return handoff
