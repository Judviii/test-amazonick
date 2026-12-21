import json
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, Field, field_validator

from app.application.processes.intake import SubmitHandoff
from app.domain.values import EventId, Payload
from app.entrypoints.api.dependencies import CompanyDep, ContainerDep

router = APIRouter(prefix="/v1/handoffs", tags=["intake"])


MAX_PAYLOAD_BYTES = 16 * 1024


class HandoffSubmission(BaseModel):
    event_id: str = Field(min_length=1, max_length=200)
    payload: dict[str, Any]

    @field_validator("payload")
    @classmethod
    def payload_fits(cls, payload: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(payload).encode()) > MAX_PAYLOAD_BYTES:
            raise ValueError(f"payload is larger than {MAX_PAYLOAD_BYTES} bytes")
        return payload


class HandoffReceipt(BaseModel):
    handoff_id: UUID
    duplicate: bool


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_200_OK: {"description": "Replay of an already accepted event"},
        status.HTTP_409_CONFLICT: {"description": "Event id reused with another payload"},
    },
)
async def submit_handoff(
    body: HandoffSubmission,
    company_id: CompanyDep,
    container: ContainerDep,
    response: Response,
) -> HandoffReceipt:
    receipt = await container.intake().submit(
        SubmitHandoff(company_id, EventId(body.event_id), Payload(body.payload))
    )
    if not receipt.is_new:
        response.status_code = status.HTTP_200_OK
    return HandoffReceipt(handoff_id=receipt.handoff_id, duplicate=not receipt.is_new)
