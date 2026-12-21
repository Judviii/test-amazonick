from datetime import timedelta
from typing import Protocol, cast
from uuid import UUID

from sqlalchemy import Table, func, select

from app.application.ports import CrmDirectory
from app.application.processes.delivery import DeliveryProcess
from app.application.processes.intake import SubmitHandoff
from app.bootstrap import Container
from app.domain.company import Company, CrmKind, DeliveryLimits
from app.domain.handoff import Handoff
from app.domain.values import CompanyId, EventId, HandoffId, OperatorId, Payload
from app.infrastructure.crm.fake_api import FakeCrmApi
from app.infrastructure.db.tables import handoff_events
from app.infrastructure.redis.streams import stream_key

ACME = CompanyId("acme")  # CRM A: idempotency keys
GLOBEX = CompanyId("globex")  # CRM B: no idempotency
API_KEYS = {ACME: "acme-key", GLOBEX: "globex-key"}
CRM_KINDS = {ACME: CrmKind.CRM_A, GLOBEX: CrmKind.CRM_B}


class DeliveryFactory(Protocol):
    def __call__(
        self, worker: str = "worker-1", crm: CrmDirectory | None = None
    ) -> DeliveryProcess: ...


async def accept(
    container: Container, company_id: CompanyId = ACME, event_id: str = "evt-1"
) -> HandoffId:
    command = SubmitHandoff(company_id, EventId(event_id), Payload({"phone": "+380501234567"}))
    return (await container.intake().submit(command)).handoff_id


async def load(container: Container, handoff_id: HandoffId) -> Handoff:
    async with container.unit_of_work() as uow:
        handoff = await uow.handoffs.get(handoff_id)
    assert handoff is not None
    return handoff


async def history(container: Container, handoff_id: HandoffId) -> list[str]:
    statement = (
        select(handoff_events.c.type)
        .where(handoff_events.c.handoff_id == handoff_id)
        .order_by(handoff_events.c.id)
    )
    async with container.engine.connect() as connection:
        return list((await connection.execute(statement)).scalars())


def operator_headers(container: Container, *companies: CompanyId) -> dict[str, str]:
    token = container.operator_tokens().issue(
        OperatorId("ops-1"), set(companies), timedelta(hours=1)
    )
    return {"Authorization": f"Bearer {token}"}


def crm_account(container: Container, company_id: CompanyId) -> FakeCrmApi:
    return container.crm.account(Company(company_id, CRM_KINDS[company_id], DeliveryLimits()))


async def count_rows(container: Container, table: Table) -> int:
    async with container.engine.connect() as connection:
        return (await connection.execute(select(func.count()).select_from(table))).scalar_one()


async def streamed_handoff_ids(container: Container, company_id: CompanyId) -> list[UUID]:
    # The client decodes responses, but redis-py types them as bytes | str.
    entries = cast(
        list[tuple[str, dict[str, str]]], await container.redis.xrange(stream_key(company_id))
    )
    return [UUID(fields["handoff_id"]) for _, fields in entries]
