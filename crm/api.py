"""HTTP layer: CRM payment-plan endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from crm import services
from crm.constants import (
    PERM_CONTRACT_WRITE,
    PERM_PAYMENT_INVOICE,
    PERM_PAYMENT_READ,
    PERM_PAYMENT_RECEIVE,
    PERM_PAYMENT_WRITE_OFF,
)
from crm.db import get_db
from crm.deps import Principal, get_principal, require
from crm.models import PaymentPlan, PaymentPlanEvent
from crm.schemas import (
    ContractCreate,
    InvoiceRequest,
    PlanBatchCreate,
    PlanPatch,
    ReceiptCreate,
    WriteOffRequest,
)

router = APIRouter(prefix="/api/crm")


@router.post("/contracts", status_code=status.HTTP_201_CREATED)
def create_contract(
    payload: ContractCreate,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_CONTRACT_WRITE)),
) -> dict:
    contract = services.create_contract(session, payload, principal)
    return services.contract_dict(contract, [])


@router.get("/contracts/{contract_id}")
def get_contract(
    contract_id: uuid.UUID,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_PAYMENT_READ)),
) -> dict:
    contract = services.load_contract(session, contract_id, principal.org_id)
    plans = services.active_plans(session, contract.id, principal.org_id)
    return services.contract_dict(contract, plans)


@router.get("/contracts/{contract_id}/payment-plans")
def list_plans(
    contract_id: uuid.UUID,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_PAYMENT_READ)),
) -> dict:
    contract = services.load_contract(session, contract_id, principal.org_id)
    plans = services.active_plans(session, contract.id, principal.org_id)
    return {
        "contract_id": str(contract.id),
        "amount_fen": contract.amount_fen,
        "plan_total_fen": sum(p.amount_due_fen for p in plans),
        "items": [services.plan_dict(p) for p in plans],
    }


@router.post("/contracts/{contract_id}/payment-plans", status_code=status.HTTP_201_CREATED)
def create_plans(
    contract_id: uuid.UUID,
    payload: PlanBatchCreate,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_CONTRACT_WRITE)),
) -> dict:
    plans = services.create_plans(session, contract_id, payload, principal)
    return {"items": [services.plan_dict(p) for p in plans], "plan_total_fen": sum(p.amount_due_fen for p in plans)}


@router.post("/contracts/{contract_id}/payment-plans/refresh-statuses")
def refresh_contract_statuses(
    contract_id: uuid.UUID,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_PAYMENT_READ)),
) -> dict:
    return services.refresh_contract_statuses(session, contract_id, principal)


@router.get("/payment-plans")
def search_plans(
    contract_id: uuid.UUID | None = Query(default=None),
    plan_status: str | None = Query(default=None, alias="status"),
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_PAYMENT_READ)),
) -> dict:
    stmt = select(PaymentPlan).where(
        PaymentPlan.org_id == principal.org_id,
        PaymentPlan.deleted_at.is_(None),
    )
    if contract_id is not None:
        stmt = stmt.where(PaymentPlan.contract_id == contract_id)
    if plan_status is not None:
        stmt = stmt.where(PaymentPlan.status == plan_status)
    rows = session.scalars(stmt.order_by(PaymentPlan.due_date, PaymentPlan.seq_no)).all()
    return {"items": [services.plan_dict(p) for p in rows], "total": len(rows)}


@router.get("/payment-plans/{plan_id}")
def get_plan(
    plan_id: uuid.UUID,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_PAYMENT_READ)),
) -> dict:
    plan = services.load_plan(session, plan_id, principal.org_id)
    return services.plan_dict(plan)


@router.get("/payment-plans/{plan_id}/events")
def get_plan_events(
    plan_id: uuid.UUID,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_PAYMENT_READ)),
) -> dict:
    plan = services.load_plan(session, plan_id, principal.org_id)
    events = session.scalars(
        select(PaymentPlanEvent)
        .where(PaymentPlanEvent.plan_id == plan.id)
        .order_by(PaymentPlanEvent.created_at, PaymentPlanEvent.id)
    ).all()
    return {
        "plan_id": str(plan.id),
        "items": [
            {
                "event_type": e.event_type,
                "from_status": e.from_status,
                "to_status": e.to_status,
                "actor_id": e.actor_id,
                "payload": e.payload,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in events
        ],
    }


@router.patch("/payment-plans/{plan_id}")
def patch_plan(
    plan_id: uuid.UUID,
    payload: PlanPatch,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_CONTRACT_WRITE)),
) -> dict:
    plan = services.patch_plan(session, plan_id, payload, principal)
    return services.plan_dict(plan)


@router.delete("/payment-plans/{plan_id}")
def delete_plan(
    plan_id: uuid.UUID,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_CONTRACT_WRITE)),
) -> dict:
    return services.delete_plan(session, plan_id, principal)


@router.post("/payment-plans/{plan_id}/receipts", status_code=status.HTTP_201_CREATED)
def create_receipt(
    plan_id: uuid.UUID,
    payload: ReceiptCreate,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_PAYMENT_RECEIVE)),
) -> dict:
    plan, receipt = services.register_receipt(session, plan_id, payload, principal)
    return {
        "receipt": {
            "id": str(receipt.id),
            "plan_id": str(receipt.plan_id),
            "amount_fen": receipt.amount_fen,
            "received_on": receipt.received_on.isoformat(),
        },
        "plan": services.plan_dict(plan),
    }


@router.post("/payment-plans/{plan_id}/write-off")
def write_off(
    plan_id: uuid.UUID,
    payload: WriteOffRequest,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_PAYMENT_WRITE_OFF)),
) -> dict:
    plan = services.write_off(session, plan_id, payload, principal)
    return services.plan_dict(plan)


@router.post("/payment-plans/{plan_id}/invoice")
def invoice(
    plan_id: uuid.UUID,
    payload: InvoiceRequest,
    session: Session = Depends(get_db),
    principal: Principal = Depends(require(PERM_PAYMENT_INVOICE)),
) -> dict:
    plan = services.invoice_action(session, plan_id, payload, principal)
    return services.plan_dict(plan)


@router.post("/payment-plans/{plan_id}/refresh-status")
def refresh_status(
    plan_id: uuid.UUID,
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> dict:
    return services.refresh_plan_status(session, plan_id, principal)
