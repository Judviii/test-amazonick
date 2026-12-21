from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.domain.company import CrmKind
from app.domain.values import HandoffStatus

metadata = MetaData(
    naming_convention={
        "pk": "pk_%(table_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
    }
)


def _one_of(column: str, values: type[HandoffStatus] | type[CrmKind]) -> str:
    allowed = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({allowed})"


TIMESTAMP = DateTime(timezone=True)


companies = Table(
    "companies",
    metadata,
    Column("id", Text, primary_key=True),
    Column("api_key_hash", Text, nullable=False, unique=True),
    Column("crm_kind", Text, nullable=False),
    Column("requests_per_second", Float, nullable=False),
    Column("burst", Integer, nullable=False),
    Column("max_in_flight", Integer, nullable=False),
    Column("created_at", TIMESTAMP, nullable=False, server_default=func.now()),
    CheckConstraint(_one_of("crm_kind", CrmKind), name="crm_kind"),
    CheckConstraint(
        "requests_per_second > 0 AND burst >= 1 AND max_in_flight >= 1", name="positive_limits"
    ),
)

handoffs = Table(
    "handoffs",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("company_id", Text, ForeignKey("companies.id"), nullable=False),
    Column("event_id", Text, nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("status", Text, nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("lease_token", BigInteger, nullable=False),
    Column("lease_owner", Text),
    Column("lease_expires_at", TIMESTAMP),
    Column("next_attempt_at", TIMESTAMP, nullable=False),
    Column("first_attempt_at", TIMESTAMP),
    Column("external_id", Text),
    Column("last_error", Text),
    Column("outcome_unknown", Boolean, nullable=False, server_default=false()),
    Column("version", Integer, nullable=False),
    Column("created_at", TIMESTAMP, nullable=False),
    Column("updated_at", TIMESTAMP, nullable=False),
    UniqueConstraint("company_id", "event_id"),
    CheckConstraint(_one_of("status", HandoffStatus), name="status"),
    CheckConstraint(
        "(status = 'in_progress') = (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)",
        name="lease_only_in_progress",
    ),
    # The reconciler's two questions: "whose lease expired?" and "what is overdue?"
    Index(
        "ix_handoffs_expiring_leases",
        "lease_expires_at",
        postgresql_where=text("status = 'in_progress'"),
    ),
    Index(
        "ix_handoffs_company_due",
        "company_id",
        "next_attempt_at",
        postgresql_where=text("status = 'pending'"),
    ),
    Index("ix_handoffs_company_status", "company_id", "status"),
)

handoff_events = Table(
    "handoff_events",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("handoff_id", UUID(as_uuid=True), ForeignKey("handoffs.id"), nullable=False),
    Column("type", Text, nullable=False),
    Column("data", JSONB, nullable=False),
    Column("occurred_at", TIMESTAMP, nullable=False),
    Index("ix_handoff_events_handoff_id", "handoff_id", "id"),
)

outbox = Table(
    "outbox",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("handoff_id", UUID(as_uuid=True), ForeignKey("handoffs.id"), nullable=False),
    Column("company_id", Text, nullable=False),
    Column("available_at", TIMESTAMP, nullable=False),
    Column("published_at", TIMESTAMP),
    Column("created_at", TIMESTAMP, nullable=False, server_default=func.now()),
    Index(
        "ix_outbox_unpublished",
        "available_at",
        postgresql_where=text("published_at IS NULL"),
    ),
)
