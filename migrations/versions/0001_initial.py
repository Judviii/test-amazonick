import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TIMESTAMP = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "companies",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("api_key_hash", sa.Text, nullable=False),
        sa.Column("crm_kind", sa.Text, nullable=False),
        sa.Column("requests_per_second", sa.Float, nullable=False),
        sa.Column("burst", sa.Integer, nullable=False),
        sa.Column("max_in_flight", sa.Integer, nullable=False),
        sa.Column("created_at", TIMESTAMP, nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_companies"),
        sa.UniqueConstraint("api_key_hash", name="uq_companies_api_key_hash"),
        sa.CheckConstraint("crm_kind IN ('crm_a', 'crm_b')", name="ck_companies_crm_kind"),
        sa.CheckConstraint(
            "requests_per_second > 0 AND burst >= 1 AND max_in_flight >= 1",
            name="ck_companies_positive_limits",
        ),
    )

    op.create_table(
        "handoffs",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("company_id", sa.Text, nullable=False),
        sa.Column("event_id", sa.Text, nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("lease_token", sa.BigInteger, nullable=False),
        sa.Column("lease_owner", sa.Text),
        sa.Column("lease_expires_at", TIMESTAMP),
        sa.Column("next_attempt_at", TIMESTAMP, nullable=False),
        sa.Column("first_attempt_at", TIMESTAMP),
        sa.Column("external_id", sa.Text),
        sa.Column("last_error", sa.Text),
        sa.Column("outcome_unknown", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_handoffs"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], name="fk_handoffs_company_id"),
        sa.UniqueConstraint("company_id", "event_id", name="uq_handoffs_company_id_event_id"),
        sa.CheckConstraint(
            "status IN ('pending', 'in_progress', 'completed', 'needs_review', 'failed', "
            "'cancelled')",
            name="ck_handoffs_status",
        ),
        sa.CheckConstraint(
            "(status = 'in_progress') = (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_handoffs_lease_only_in_progress",
        ),
    )
    op.create_index(
        "ix_handoffs_expiring_leases",
        "handoffs",
        ["lease_expires_at"],
        postgresql_where=sa.text("status = 'in_progress'"),
    )
    op.create_index(
        "ix_handoffs_company_due",
        "handoffs",
        ["company_id", "next_attempt_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index("ix_handoffs_company_status", "handoffs", ["company_id", "status"])

    op.create_table(
        "handoff_events",
        sa.Column("id", sa.BigInteger, sa.Identity(), nullable=False),
        sa.Column("handoff_id", UUID(as_uuid=True), nullable=False),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column("data", JSONB, nullable=False),
        sa.Column("occurred_at", TIMESTAMP, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_handoff_events"),
        sa.ForeignKeyConstraint(
            ["handoff_id"], ["handoffs.id"], name="fk_handoff_events_handoff_id"
        ),
    )
    op.create_index("ix_handoff_events_handoff_id", "handoff_events", ["handoff_id", "id"])

    op.create_table(
        "outbox",
        sa.Column("id", sa.BigInteger, sa.Identity(), nullable=False),
        sa.Column("handoff_id", UUID(as_uuid=True), nullable=False),
        sa.Column("company_id", sa.Text, nullable=False),
        sa.Column("available_at", TIMESTAMP, nullable=False),
        sa.Column("published_at", TIMESTAMP),
        sa.Column("created_at", TIMESTAMP, nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_outbox"),
        sa.ForeignKeyConstraint(["handoff_id"], ["handoffs.id"], name="fk_outbox_handoff_id"),
    )
    op.create_index(
        "ix_outbox_unpublished",
        "outbox",
        ["available_at"],
        postgresql_where=sa.text("published_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_table("outbox")
    op.drop_table("handoff_events")
    op.drop_table("handoffs")
    op.drop_table("companies")
