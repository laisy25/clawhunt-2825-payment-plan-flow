"""SQLAlchemy 2.0 models for the CRM payment-plan slice."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from crm.constants import (
    INVOICE_NOT_INVOICED,
    STATUS_PENDING,
    PAYMENT_STATUSES,
    INVOICE_STATUSES,
)


class Base(DeclarativeBase):
    pass


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


class TenantMixin:
    """Columns shared by every business table (id/org/site/audit/soft delete)."""

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Contract(TenantMixin, Base):
    __tablename__ = "crm_contracts"
    __table_args__ = (
        UniqueConstraint("org_id", "contract_no", name="uq_crm_contracts_org_no"),
        CheckConstraint("amount_fen > 0", name="ck_crm_contracts_amount_positive"),
        CheckConstraint("end_date >= start_date", name="ck_crm_contracts_date_order"),
        Index("ix_crm_contracts_org_deleted", "org_id", "deleted_at"),
    )

    contract_no: Mapped[str] = mapped_column(String(64), nullable=False)
    amount_fen: Mapped[int] = mapped_column(BigInteger, nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)

    payment_plans: Mapped[list["PaymentPlan"]] = relationship(
        back_populates="contract", cascade="all, delete-orphan", lazy="selectin"
    )


class PaymentPlan(TenantMixin, Base):
    __tablename__ = "crm_payment_plans"
    __table_args__ = (
        UniqueConstraint("contract_id", "seq_no", name="uq_crm_payment_plans_contract_seq"),
        CheckConstraint("seq_no >= 1", name="ck_crm_payment_plans_seq_positive"),
        CheckConstraint("amount_due_fen > 0", name="ck_crm_payment_plans_due_positive"),
        CheckConstraint("amount_paid_fen >= 0", name="ck_crm_payment_plans_paid_non_negative"),
        CheckConstraint(
            "status IN ('pending','due','partial','paid','overdue','written_off')",
            name="ck_crm_payment_plans_status",
        ),
        CheckConstraint(
            "invoice_status IN ('not_invoiced','applied','invoiced','red_reversed')",
            name="ck_crm_payment_plans_invoice_status",
        ),
        Index("ix_crm_payment_plans_contract_due", "contract_id", "due_date"),
        Index("ix_crm_payment_plans_org_status", "org_id", "status"),
    )

    contract_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_contracts.id", ondelete="CASCADE"), nullable=False
    )
    seq_no: Mapped[int] = mapped_column(nullable=False)
    amount_due_fen: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_paid_fen: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default=text("0"))
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=STATUS_PENDING, server_default=STATUS_PENDING
    )
    invoice_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=INVOICE_NOT_INVOICED, server_default=INVOICE_NOT_INVOICED
    )
    invoice_no: Mapped[str | None] = mapped_column(String(32), nullable=True)
    invoice_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    invoiced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    written_off_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    write_off_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    written_off_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    contract: Mapped[Contract] = relationship(back_populates="payment_plans")
    receipts: Mapped[list["PaymentReceipt"]] = relationship(
        back_populates="plan", cascade="all, delete-orphan", lazy="selectin"
    )
    events: Mapped[list["PaymentPlanEvent"]] = relationship(
        back_populates="plan", cascade="all, delete-orphan", lazy="selectin"
    )


class PaymentReceipt(TenantMixin, Base):
    __tablename__ = "crm_payment_receipts"
    __table_args__ = (
        CheckConstraint("amount_fen > 0", name="ck_crm_payment_receipts_amount_positive"),
        Index("ix_crm_payment_receipts_plan", "plan_id"),
    )

    plan_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_payment_plans.id", ondelete="CASCADE"), nullable=False
    )
    amount_fen: Mapped[int] = mapped_column(BigInteger, nullable=False)
    received_on: Mapped[date] = mapped_column(Date, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    plan: Mapped[PaymentPlan] = relationship(back_populates="receipts")


class PaymentPlanEvent(TenantMixin, Base):
    """Append-only trail for receipts / write-off / invoice transitions."""

    __tablename__ = "crm_payment_plan_events"
    __table_args__ = (Index("ix_crm_payment_plan_events_plan", "plan_id", "created_at"),)

    plan_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_payment_plans.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    plan: Mapped[PaymentPlan] = relationship(back_populates="events")


# Guard: keep CHECK constraints and Python constants in sync at import time.
assert set(PAYMENT_STATUSES) == {"pending", "due", "partial", "paid", "overdue", "written_off"}
assert set(INVOICE_STATUSES) == {"not_invoiced", "applied", "invoiced", "red_reversed"}
