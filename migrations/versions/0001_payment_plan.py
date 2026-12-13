"""crm payment plans

Revision ID: 0001_payment_plan
Revises:
Create Date: 2026-12-13 21:30:00

Creates the four tables of the CRM payment-plan slice:
crm_contracts, crm_payment_plans, crm_payment_receipts, crm_payment_plan_events.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_payment_plan"
down_revision = None
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")


def _tenant_columns() -> list[sa.Column]:
    return [
        sa.Column("id", UUID, primary_key=True, nullable=False),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "crm_contracts",
        *_tenant_columns(),
        sa.Column("contract_no", sa.String(length=64), nullable=False),
        sa.Column("amount_fen", sa.BigInteger(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.UniqueConstraint("org_id", "contract_no", name="uq_crm_contracts_org_no"),
        sa.CheckConstraint("amount_fen > 0", name="ck_crm_contracts_amount_positive"),
        sa.CheckConstraint("end_date >= start_date", name="ck_crm_contracts_date_order"),
    )
    op.create_index("ix_crm_contracts_org_id", "crm_contracts", ["org_id"])
    op.create_index("ix_crm_contracts_org_deleted", "crm_contracts", ["org_id", "deleted_at"])

    op.create_table(
        "crm_payment_plans",
        *_tenant_columns(),
        sa.Column("contract_id", UUID, nullable=False),
        sa.Column("seq_no", sa.Integer(), nullable=False),
        sa.Column("amount_due_fen", sa.BigInteger(), nullable=False),
        sa.Column("amount_paid_fen", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column(
            "invoice_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'not_invoiced'"),
        ),
        sa.Column("invoice_no", sa.String(length=32), nullable=True),
        sa.Column("invoice_date", sa.Date(), nullable=True),
        sa.Column("invoiced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("written_off_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("write_off_reason", sa.Text(), nullable=True),
        sa.Column("written_off_by", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["contract_id"], ["crm_contracts.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("contract_id", "seq_no", name="uq_crm_payment_plans_contract_seq"),
        sa.CheckConstraint("seq_no >= 1", name="ck_crm_payment_plans_seq_positive"),
        sa.CheckConstraint("amount_due_fen > 0", name="ck_crm_payment_plans_due_positive"),
        sa.CheckConstraint("amount_paid_fen >= 0", name="ck_crm_payment_plans_paid_non_negative"),
        sa.CheckConstraint(
            "status IN ('pending','due','partial','paid','overdue','written_off')",
            name="ck_crm_payment_plans_status",
        ),
        sa.CheckConstraint(
            "invoice_status IN ('not_invoiced','applied','invoiced','red_reversed')",
            name="ck_crm_payment_plans_invoice_status",
        ),
    )
    op.create_index("ix_crm_payment_plans_org_id", "crm_payment_plans", ["org_id"])
    op.create_index("ix_crm_payment_plans_contract_due", "crm_payment_plans", ["contract_id", "due_date"])
    op.create_index("ix_crm_payment_plans_org_status", "crm_payment_plans", ["org_id", "status"])

    op.create_table(
        "crm_payment_receipts",
        *_tenant_columns(),
        sa.Column("plan_id", UUID, nullable=False),
        sa.Column("amount_fen", sa.BigInteger(), nullable=False),
        sa.Column("received_on", sa.Date(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["plan_id"], ["crm_payment_plans.id"], ondelete="CASCADE"),
        sa.CheckConstraint("amount_fen > 0", name="ck_crm_payment_receipts_amount_positive"),
    )
    op.create_index("ix_crm_payment_receipts_org_id", "crm_payment_receipts", ["org_id"])
    op.create_index("ix_crm_payment_receipts_plan", "crm_payment_receipts", ["plan_id"])

    op.create_table(
        "crm_payment_plan_events",
        *_tenant_columns(),
        sa.Column("plan_id", UUID, nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("from_status", sa.String(length=16), nullable=True),
        sa.Column("to_status", sa.String(length=16), nullable=True),
        sa.Column("actor_id", sa.String(length=64), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.ForeignKeyConstraint(["plan_id"], ["crm_payment_plans.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_crm_payment_plan_events_org_id", "crm_payment_plan_events", ["org_id"])
    op.create_index(
        "ix_crm_payment_plan_events_plan", "crm_payment_plan_events", ["plan_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_crm_payment_plan_events_plan", table_name="crm_payment_plan_events")
    op.drop_index("ix_crm_payment_plan_events_org_id", table_name="crm_payment_plan_events")
    op.drop_table("crm_payment_plan_events")

    op.drop_index("ix_crm_payment_receipts_plan", table_name="crm_payment_receipts")
    op.drop_index("ix_crm_payment_receipts_org_id", table_name="crm_payment_receipts")
    op.drop_table("crm_payment_receipts")

    op.drop_index("ix_crm_payment_plans_org_status", table_name="crm_payment_plans")
    op.drop_index("ix_crm_payment_plans_contract_due", table_name="crm_payment_plans")
    op.drop_index("ix_crm_payment_plans_org_id", table_name="crm_payment_plans")
    op.drop_table("crm_payment_plans")

    op.drop_index("ix_crm_contracts_org_deleted", table_name="crm_contracts")
    op.drop_index("ix_crm_contracts_org_id", table_name="crm_contracts")
    op.drop_table("crm_contracts")
