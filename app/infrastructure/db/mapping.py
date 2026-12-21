import dataclasses
from datetime import datetime
from typing import Any

from sqlalchemy import RowMapping

from app.domain.company import Company, CrmKind, DeliveryLimits
from app.domain.events import DomainEvent
from app.domain.handoff import Handoff
from app.domain.values import (
    CompanyId,
    EventId,
    HandoffId,
    HandoffStatus,
    Lease,
    Payload,
    WorkerId,
)


def handoff_from_row(row: RowMapping) -> Handoff:
    lease = None
    if row["lease_owner"] is not None:
        lease = Lease(
            owner=WorkerId(row["lease_owner"]),
            token=row["lease_token"],
            expires_at=row["lease_expires_at"],
        )
    return Handoff(
        id=HandoffId(row["id"]),
        company_id=CompanyId(row["company_id"]),
        event_id=EventId(row["event_id"]),
        payload=Payload(row["payload"]),
        status=HandoffStatus(row["status"]),
        attempts=row["attempts"],
        lease_token=row["lease_token"],
        lease=lease,
        next_attempt_at=row["next_attempt_at"],
        first_attempt_at=row["first_attempt_at"],
        external_id=row["external_id"],
        last_error=row["last_error"],
        outcome_unknown=row["outcome_unknown"],
        version=row["version"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def handoff_to_row(handoff: Handoff) -> dict[str, Any]:
    lease = handoff.lease
    return {
        "id": handoff.id,
        "company_id": handoff.company_id,
        "event_id": handoff.event_id,
        "payload": handoff.payload.data,
        "status": handoff.status.value,
        "attempts": handoff.attempts,
        "lease_token": handoff.lease_token,
        "lease_owner": lease.owner if lease else None,
        "lease_expires_at": lease.expires_at if lease else None,
        "next_attempt_at": handoff.next_attempt_at,
        "first_attempt_at": handoff.first_attempt_at,
        "external_id": handoff.external_id,
        "last_error": handoff.last_error,
        "outcome_unknown": handoff.outcome_unknown,
        "version": handoff.version,
        "created_at": handoff.created_at,
        "updated_at": handoff.updated_at,
    }


def company_from_row(row: RowMapping) -> Company:
    return Company(
        id=CompanyId(row["id"]),
        crm_kind=CrmKind(row["crm_kind"]),
        limits=DeliveryLimits(
            requests_per_second=row["requests_per_second"],
            burst=row["burst"],
            max_in_flight=row["max_in_flight"],
        ),
    )


def event_to_row(handoff_id: HandoffId, event: DomainEvent) -> dict[str, Any]:
    data = {
        field.name: _to_json(getattr(event, field.name))
        for field in dataclasses.fields(event)
        if field.name != "occurred_at"
    }
    return {
        "handoff_id": handoff_id,
        "type": type(event).__name__,
        "data": data,
        "occurred_at": event.occurred_at,
    }


def _to_json(value: object) -> object:
    return value.isoformat() if isinstance(value, datetime) else value
