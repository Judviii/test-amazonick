from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from app.application.processes.recovery import (
    Cancel,
    Decision,
    Requeue,
    ResolveManually,
    Target,
)
from app.domain.values import CompanyId, HandoffId, HandoffStatus
from app.entrypoints.api.dependencies import ContainerDep, OperatorDep

router = APIRouter(prefix="/v1/operator/companies/{company_id}/handoffs", tags=["operator"])


class HandoffSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    company_id: str
    event_id: str
    status: HandoffStatus
    attempts: int
    version: int
    next_attempt_at: datetime
    first_attempt_at: datetime | None
    external_id: str | None
    last_error: str | None
    outcome_unknown: bool
    created_at: datetime
    updated_at: datetime


class HistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    type: str
    occurred_at: datetime
    data: dict[str, Any]


class HandoffDetails(HandoffSummary):
    payload: dict[str, Any]
    history: list[HistoryItem]


class RequeueBody(BaseModel):
    action: Literal["requeue"]
    confirmed_absent_in_crm: bool = Field(
        default=False,
        description="I checked the CRM and the task is not there. Required when "
        "a resend could create a duplicate.",
    )


class ResolveBody(BaseModel):
    action: Literal["resolve"]
    external_id: str = Field(min_length=1, description="The task id found in the CRM")


class CancelBody(BaseModel):
    action: Literal["cancel"]


class DecisionBody(BaseModel):
    expected_version: int = Field(description="The version the operator was looking at")
    note: str = Field(min_length=1, max_length=1000, description="Why; kept in the history")
    decision: Annotated[RequeueBody | ResolveBody | CancelBody, Field(discriminator="action")]

    def to_decision(self) -> Decision:
        match self.decision:
            case RequeueBody(confirmed_absent_in_crm=confirmed):
                return Requeue(confirmed)
            case ResolveBody(external_id=external_id):
                return ResolveManually(external_id)
            case CancelBody():
                return Cancel()


@router.get("")
async def list_handoffs(
    company_id: str,
    operator: OperatorDep,
    container: ContainerDep,
    status: HandoffStatus = HandoffStatus.NEEDS_REVIEW,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[HandoffSummary]:
    found = await container.recovery().find(operator, CompanyId(company_id), status, limit)
    return [HandoffSummary.model_validate(handoff) for handoff in found]


@router.get("/{handoff_id}")
async def inspect_handoff(
    company_id: str, handoff_id: UUID, operator: OperatorDep, container: ContainerDep
) -> HandoffDetails:
    report = await container.recovery().inspect(
        operator, CompanyId(company_id), HandoffId(handoff_id)
    )
    return HandoffDetails(
        **HandoffSummary.model_validate(report.handoff).model_dump(),
        payload=report.handoff.payload.data,
        history=[HistoryItem.model_validate(entry) for entry in report.history],
    )


@router.post("/{handoff_id}/decisions")
async def decide(
    company_id: str,
    handoff_id: UUID,
    body: DecisionBody,
    operator: OperatorDep,
    container: ContainerDep,
) -> HandoffSummary:
    target = Target(CompanyId(company_id), HandoffId(handoff_id), body.expected_version)
    handoff = await container.recovery().decide(operator, target, body.to_decision(), body.note)
    return HandoffSummary.model_validate(handoff)
