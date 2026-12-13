"""Business services: period set writes, receipts, write-off and invoice flow."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from crm.constants import (
    INVOICE_ACTION_APPLY,
    INVOICE_ACTION_ISSUE,
    INVOICE_ACTION_RED_REVERSE,
    INVOICE_INVOICED,
    INVOICE_TRANSITIONS,
    STATUS_OVERDUE,
    STATUS_WRITTEN_OFF,
)
from crm.deps import Principal
from crm.errors import ApiError, conflict, not_found, unprocessable
from crm.models import Contract, PaymentPlan, PaymentPlanEvent, PaymentReceipt
from crm.validation.payment_plan import derive_payment_status, validate_plan_set

INVOICE_NO_RE = re.compile(r"^(?:[0-9]{8}|[0-9]{20})$")


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def today() -> date:
    return date.today()


def _event(
    session: Session,
    plan: PaymentPlan,
    event_type: str,
    *,
    actor_id: str,
    from_status: str | None = None,
    to_status: str | None = None,
    payload: dict | None = None,
) -> None:
    # A plan that was just session.add()-ed has no id until the first flush.
    if plan.id is None:
        session.flush()
    session.add(
        PaymentPlanEvent(
            org_id=plan.org_id,
            site_id=plan.site_id,
            plan_id=plan.id,
            event_type=event_type,
            from_status=from_status,
            to_status=to_status,
            actor_id=actor_id,
            created_by=actor_id,
            payload=payload,
        )
    )


def plan_dict(plan: PaymentPlan) -> dict:
    return {
        "id": str(plan.id),
        "org_id": str(plan.org_id),
        "contract_id": str(plan.contract_id),
        "seq_no": plan.seq_no,
        "amount_due_fen": plan.amount_due_fen,
        "amount_paid_fen": plan.amount_paid_fen,
        "outstanding_fen": plan.amount_due_fen - plan.amount_paid_fen,
        "due_date": plan.due_date.isoformat(),
        "status": plan.status,
        "invoice_status": plan.invoice_status,
        "invoice_no": plan.invoice_no,
        "invoice_date": plan.invoice_date.isoformat() if plan.invoice_date else None,
        "invoiced_at": plan.invoiced_at.isoformat() if plan.invoiced_at else None,
        "written_off_at": plan.written_off_at.isoformat() if plan.written_off_at else None,
        "write_off_reason": plan.write_off_reason,
        "written_off_by": plan.written_off_by,
        "created_at": plan.created_at.isoformat() if plan.created_at else None,
        "updated_at": plan.updated_at.isoformat() if plan.updated_at else None,
    }


def contract_dict(contract: Contract, plans: list[PaymentPlan]) -> dict:
    active = [p for p in plans if p.deleted_at is None]
    return {
        "id": str(contract.id),
        "org_id": str(contract.org_id),
        "site_id": str(contract.site_id),
        "contract_no": contract.contract_no,
        "amount_fen": contract.amount_fen,
        "start_date": contract.start_date.isoformat(),
        "end_date": contract.end_date.isoformat(),
        "plan_count": len(active),
        "plan_total_fen": sum(p.amount_due_fen for p in active),
        "plans": [plan_dict(p) for p in active],
    }


def load_contract(session: Session, contract_id: uuid.UUID, org_id: uuid.UUID) -> Contract:
    contract = session.scalar(
        select(Contract).where(
            Contract.id == contract_id,
            Contract.org_id == org_id,
            Contract.deleted_at.is_(None),
        )
    )
    if contract is None:
        raise not_found("CRM_CONTRACT_NOT_FOUND", "contract not found", contract_id=str(contract_id))
    return contract


def load_plan(session: Session, plan_id: uuid.UUID, org_id: uuid.UUID) -> PaymentPlan:
    plan = session.scalar(
        select(PaymentPlan).where(
            PaymentPlan.id == plan_id,
            PaymentPlan.org_id == org_id,
            PaymentPlan.deleted_at.is_(None),
        )
    )
    if plan is None:
        raise not_found("CRM_PAYMENT_PLAN_NOT_FOUND", "payment plan not found", plan_id=str(plan_id))
    return plan


def active_plans(session: Session, contract_id: uuid.UUID, org_id: uuid.UUID) -> list[PaymentPlan]:
    rows = session.scalars(
        select(PaymentPlan)
        .where(
            PaymentPlan.contract_id == contract_id,
            PaymentPlan.org_id == org_id,
            PaymentPlan.deleted_at.is_(None),
        )
        .order_by(PaymentPlan.seq_no)
    ).all()
    return list(rows)


def _apply_derived_status(plan: PaymentPlan, *, as_of: date | None = None) -> str:
    status = derive_payment_status(plan, as_of or today())
    plan.status = status
    return status


# ---------------------------------------------------------------------------
# contracts
# ---------------------------------------------------------------------------
def create_contract(session: Session, payload, principal: Principal) -> Contract:
    contract = Contract(
        org_id=principal.org_id,
        # An explicit site_id in the payload must be honoured, not silently dropped.
        site_id=payload.site_id or principal.site_id,
        contract_no=payload.contract_no,
        amount_fen=payload.amount_fen,
        start_date=payload.start_date,
        end_date=payload.end_date,
        created_by=principal.actor_id,
    )
    session.add(contract)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise conflict(
            "CRM_CONTRACT_NO_DUPLICATE",
            "contract_no already exists in this organization",
            contract_no=payload.contract_no,
        ) from exc
    session.refresh(contract)
    return contract


# ---------------------------------------------------------------------------
# period set writes (all of them re-validate the whole set)
# ---------------------------------------------------------------------------
def create_plans(session: Session, contract_id: uuid.UUID, payload, principal: Principal) -> list[PaymentPlan]:
    contract = load_contract(session, contract_id, principal.org_id)
    existing = active_plans(session, contract.id, principal.org_id)
    # Validate the *resulting* period set: existing periods plus the new batch.
    candidates: list[dict | PaymentPlan] = list(existing) + [
        {
            "seq_no": item.seq_no,
            "amount_due_fen": item.amount_due_fen,
            "due_date": item.due_date,
            "amount_paid_fen": 0,
        }
        for item in payload.plans
    ]
    validate_plan_set(contract, candidates)

    plans: list[PaymentPlan] = []
    for item in payload.plans:
        plan = PaymentPlan(
            org_id=contract.org_id,
            site_id=contract.site_id,
            contract_id=contract.id,
            seq_no=item.seq_no,
            amount_due_fen=item.amount_due_fen,
            amount_paid_fen=0,
            due_date=item.due_date,
            created_by=principal.actor_id,
        )
        session.add(plan)
        plans.append(plan)

    for plan in plans:
        _apply_derived_status(plan)
        _event(
            session,
            plan,
            "plan_created",
            actor_id=principal.actor_id,
            to_status=plan.status,
            payload={"amount_due_fen": plan.amount_due_fen, "due_date": plan.due_date.isoformat()},
        )
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise conflict(
            "CRM_PAYMENT_SEQ_CONFLICT",
            "a period with the same seq_no was created concurrently",
            contract_id=str(contract.id),
        ) from exc
    for plan in plans:
        session.refresh(plan)
    return plans


def patch_plan(
    session: Session, plan_id: uuid.UUID, payload, principal: Principal
) -> PaymentPlan:
    if payload.amount_due_fen is None and payload.due_date is None:
        raise unprocessable(
            "CRM_PAYMENT_PLAN_NO_CHANGES", "at least one of amount_due_fen / due_date is required"
        )
    plan = load_plan(session, plan_id, principal.org_id)
    contract = load_contract(session, plan.contract_id, principal.org_id)

    previous_due = plan.due_date
    previous_amount = plan.amount_due_fen
    if payload.amount_due_fen is not None:
        plan.amount_due_fen = payload.amount_due_fen
    if payload.due_date is not None:
        plan.due_date = payload.due_date

    plans = active_plans(session, contract.id, principal.org_id)
    try:
        validate_plan_set(contract, plans)
    except ApiError:
        session.rollback()
        raise

    status_before = plan.status
    _apply_derived_status(plan)  # due_date change => derive immediately
    _event(
        session,
        plan,
        "plan_updated",
        actor_id=principal.actor_id,
        from_status=status_before,
        to_status=plan.status,
        payload={
            "amount_due_fen": {"from": previous_amount, "to": plan.amount_due_fen},
            "due_date": {"from": previous_due.isoformat(), "to": plan.due_date.isoformat()},
        },
    )
    session.commit()
    session.refresh(plan)
    return plan


def delete_plan(session: Session, plan_id: uuid.UUID, principal: Principal) -> dict:
    plan = load_plan(session, plan_id, principal.org_id)
    contract = load_contract(session, plan.contract_id, principal.org_id)
    if plan.amount_paid_fen > 0:
        raise conflict(
            "CRM_PAYMENT_PLAN_HAS_RECEIPTS",
            "a period with received money cannot be deleted",
            plan_id=str(plan.id),
            amount_paid_fen=plan.amount_paid_fen,
        )
    plan.deleted_at = utcnow()
    remaining = [
        p
        for p in active_plans(session, contract.id, principal.org_id)
        if p.id != plan.id
    ]
    try:
        validate_plan_set(contract, remaining)
    except ApiError:
        session.rollback()
        raise
    session.commit()
    return {"deleted": True, "plan_id": str(plan_id), "remaining_plan_count": len(remaining)}


# ---------------------------------------------------------------------------
# receipts -> derive immediately
# ---------------------------------------------------------------------------
def register_receipt(session: Session, plan_id: uuid.UUID, payload, principal: Principal) -> tuple[PaymentPlan, PaymentReceipt]:
    plan = load_plan(session, plan_id, principal.org_id)
    if plan.status == STATUS_WRITTEN_OFF:
        raise conflict(
            "CRM_PAYMENT_PLAN_WRITTEN_OFF",
            "cannot register a receipt on a written-off period",
            plan_id=str(plan.id),
        )
    outstanding = plan.amount_due_fen - plan.amount_paid_fen
    if payload.amount_fen > outstanding:
        raise unprocessable(
            "CRM_PAYMENT_OVERPAY",
            "receipt exceeds the outstanding amount of the period",
            amount_fen=payload.amount_fen,
            outstanding_fen=outstanding,
            amount_due_fen=plan.amount_due_fen,
            amount_paid_fen=plan.amount_paid_fen,
        )
    receipt = PaymentReceipt(
        org_id=plan.org_id,
        site_id=plan.site_id,
        plan_id=plan.id,
        amount_fen=payload.amount_fen,
        received_on=payload.received_on or today(),
        note=payload.note,
        created_by=principal.actor_id,
    )
    session.add(receipt)
    plan.amount_paid_fen += payload.amount_fen
    status_before = plan.status
    _apply_derived_status(plan)
    _event(
        session,
        plan,
        "receipt_registered",
        actor_id=principal.actor_id,
        from_status=status_before,
        to_status=plan.status,
        payload={"amount_fen": payload.amount_fen, "received_on": receipt.received_on.isoformat()},
    )
    session.commit()
    session.refresh(plan)
    session.refresh(receipt)
    return plan, receipt


# ---------------------------------------------------------------------------
# write-off: overdue only
# ---------------------------------------------------------------------------
def write_off(session: Session, plan_id: uuid.UUID, payload, principal: Principal) -> PaymentPlan:
    plan = load_plan(session, plan_id, principal.org_id)
    derived = derive_payment_status(plan, today())
    if derived != STATUS_OVERDUE:
        raise conflict(
            "CRM_WRITE_OFF_NOT_ALLOWED",
            "only an overdue period can be written off",
            plan_id=str(plan.id),
            current_status=derived,
            required_status=STATUS_OVERDUE,
        )
    reason = (payload.reason or "").strip()
    if not reason:
        raise unprocessable("CRM_WRITE_OFF_REASON_REQUIRED", "write-off reason is required")

    previous = plan.status
    plan.status = STATUS_WRITTEN_OFF
    plan.written_off_at = utcnow()
    plan.write_off_reason = reason
    plan.written_off_by = principal.actor_id
    _event(
        session,
        plan,
        "written_off",
        actor_id=principal.actor_id,
        from_status=previous,
        to_status=STATUS_WRITTEN_OFF,
        payload={"reason": reason, "outstanding_fen": plan.amount_due_fen - plan.amount_paid_fen},
    )
    session.commit()
    session.refresh(plan)
    return plan


# ---------------------------------------------------------------------------
# invoice state machine
# ---------------------------------------------------------------------------
def _validate_invoice_no(invoice_no: str | None) -> str:
    if invoice_no is None or invoice_no == "":
        raise unprocessable(
            "CRM_INVOICE_NO_REQUIRED", "invoice_no is required when issuing an invoice"
        )
    if not INVOICE_NO_RE.fullmatch(invoice_no):
        raise unprocessable(
            "CRM_INVOICE_NO_INVALID",
            "invoice_no must be exactly 8 or 20 digits",
            invoice_no=invoice_no,
            allowed_lengths=[8, 20],
            received_length=len(invoice_no),
        )
    return invoice_no


def invoice_action(session: Session, plan_id: uuid.UUID, payload, principal: Principal) -> PaymentPlan:
    plan = load_plan(session, plan_id, principal.org_id)
    current = plan.invoice_status
    action = payload.action
    target = INVOICE_TRANSITIONS.get((current, action))
    if target is None:
        allowed = sorted(a for (src, a) in INVOICE_TRANSITIONS if src == current)
        raise conflict(
            "CRM_INVOICE_INVALID_TRANSITION",
            f"invoice action {action} is not allowed from {current}",
            from_status=current,
            action=action,
            allowed_actions=allowed,
        )

    invoice_no = plan.invoice_no
    invoice_date = plan.invoice_date
    if action == INVOICE_ACTION_ISSUE:
        invoice_no = _validate_invoice_no(payload.invoice_no)
        invoice_date = payload.invoice_date or today()
        if invoice_date > today():
            raise unprocessable(
                "CRM_INVOICE_DATE_INVALID",
                "invoice_date must not be in the future",
                invoice_date=invoice_date.isoformat(),
                today=today().isoformat(),
            )
    elif action == INVOICE_ACTION_APPLY:
        # re-apply after a red reversal starts a fresh invoice cycle
        invoice_no = None
        invoice_date = None
        plan.invoiced_at = None
    elif action == INVOICE_ACTION_RED_REVERSE:
        if payload.invoice_no is not None and payload.invoice_no not in ("", plan.invoice_no):
            raise unprocessable(
                "CRM_INVOICE_NO_MISMATCH",
                "red_reverse must reference the invoice number already issued",
                issued_invoice_no=plan.invoice_no,
                invoice_no=payload.invoice_no,
            )

    previous = current
    plan.invoice_status = target
    plan.invoice_no = invoice_no
    plan.invoice_date = invoice_date
    if target == INVOICE_INVOICED:
        plan.invoiced_at = utcnow()
    _event(
        session,
        plan,
        "invoice_" + action,
        actor_id=principal.actor_id,
        from_status=previous,
        to_status=target,
        payload={"invoice_no": invoice_no, "invoice_date": invoice_date.isoformat() if invoice_date else None},
    )
    session.commit()
    session.refresh(plan)
    return plan


# ---------------------------------------------------------------------------
# status refresh (same pure function used by the day-end batch of another ticket)
# ---------------------------------------------------------------------------
def refresh_plan_status(session: Session, plan_id: uuid.UUID, principal: Principal) -> dict:
    plan = load_plan(session, plan_id, principal.org_id)
    previous = plan.status
    current = _apply_derived_status(plan)
    if current != previous:
        _event(
            session,
            plan,
            "status_refreshed",
            actor_id=principal.actor_id,
            from_status=previous,
            to_status=current,
        )
    session.commit()
    session.refresh(plan)
    return {"plan_id": str(plan.id), "previous_status": previous, "status": current, "changed": current != previous}


def refresh_contract_statuses(
    session: Session, contract_id: uuid.UUID, principal: Principal
) -> dict:
    contract = load_contract(session, contract_id, principal.org_id)
    items = []
    changed = 0
    for plan in active_plans(session, contract.id, principal.org_id):
        previous = plan.status
        current = _apply_derived_status(plan)
        if current != previous:
            changed += 1
            _event(
                session,
                plan,
                "status_refreshed",
                actor_id=principal.actor_id,
                from_status=previous,
                to_status=current,
            )
        items.append({"plan_id": str(plan.id), "previous_status": previous, "status": current})
    session.commit()
    return {"checked": len(items), "changed": changed, "items": items}
