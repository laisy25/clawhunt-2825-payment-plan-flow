"""Boundary hardening: values that used to reach the driver and answer 500.

Round-2 review reproduced three 500s against a live uvicorn instance:

* ``amount_fen`` wider than BIGINT  -> ``psycopg NumericValueOutOfRange``;
* ``X-Actor-Id`` longer than 64     -> ``created_by`` VARCHAR(64) overflow;
* ``start_date``/``end_date`` at the calendar edges -> ``OverflowError`` while
  computing the ``[start-30d, end+90d]`` window or ``due_date + grace``.

Every case below must be a 422 (or a valid 201 at the exact limit), never 5xx.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from crm.constants import MAX_AMOUNT_FEN
from crm.errors import PlanValidationError
from crm.validation.payment_plan import derive_payment_status, due_date_window, validate_plan_set
from tests.support import assert_error, create_contract, create_plans

TOO_BIG = MAX_AMOUNT_FEN + 1  # 2**63


# ---------------------------------------------------------------------------
# money must stay inside BIGINT
# ---------------------------------------------------------------------------
def test_oversized_contract_amount_is_a_422_not_a_500(client):
    response = client.post(
        "/api/crm/contracts",
        json={
            "contract_no": "TOO-BIG",
            "amount_fen": TOO_BIG,
            "start_date": date.today().isoformat(),
            "end_date": date.today().isoformat(),
        },
    )
    detail = assert_error(response, 422, "CRM_VALIDATION_ERROR")
    assert detail["details"]["errors"][0]["loc"] == ["body", "amount_fen"]


def test_bigint_upper_bound_is_accepted_end_to_end(client, today):
    contract = create_contract(client, MAX_AMOUNT_FEN, start=today - timedelta(days=90))
    assert contract["amount_fen"] == MAX_AMOUNT_FEN

    created = create_plans(client, contract["id"], [(1, MAX_AMOUNT_FEN, today + timedelta(days=30))])
    assert created.status_code == 201, created.text
    plan = created.json()["items"][0]

    receipt = client.post(f"/api/crm/payment-plans/{plan['id']}/receipts", json={"amount_fen": MAX_AMOUNT_FEN})
    assert receipt.status_code == 201, receipt.text
    assert receipt.json()["plan"]["status"] == "paid"
    assert receipt.json()["plan"]["amount_paid_fen"] == MAX_AMOUNT_FEN


def test_oversized_plan_amount_is_a_422_not_a_500(client, today):
    contract = create_contract(client, 100_000)
    response = create_plans(client, contract["id"], [(1, TOO_BIG, today + timedelta(days=30))])
    detail = assert_error(response, 422, "CRM_VALIDATION_ERROR")
    assert detail["details"]["errors"][0]["loc"][:3] == ["body", "plans", "0"]

    listed = client.get(f"/api/crm/contracts/{contract['id']}/payment-plans").json()
    assert listed["items"] == []


def test_oversized_patch_and_receipt_amounts_are_rejected(client, today):
    contract = create_contract(client, 100_000)
    plan_id = create_plans(client, contract["id"], [(1, 100_000, today + timedelta(days=30))]).json()["items"][0]["id"]

    assert_error(
        client.patch(f"/api/crm/payment-plans/{plan_id}", json={"amount_due_fen": TOO_BIG}),
        422,
        "CRM_VALIDATION_ERROR",
    )
    assert_error(
        client.post(f"/api/crm/payment-plans/{plan_id}/receipts", json={"amount_fen": TOO_BIG}),
        422,
        "CRM_VALIDATION_ERROR",
    )
    # nothing changed
    current = client.get(f"/api/crm/payment-plans/{plan_id}").json()
    assert current["amount_due_fen"] == 100_000
    assert current["amount_paid_fen"] == 0


def test_domain_layer_rejects_an_oversized_amount():
    contract = {"amount_fen": TOO_BIG, "start_date": date.today(), "end_date": date.today()}
    plans = [{"seq_no": 1, "amount_due_fen": TOO_BIG, "due_date": date.today()}]
    with pytest.raises(PlanValidationError) as excinfo:
        validate_plan_set(contract, plans)
    error = excinfo.value
    assert error.code == "CRM_PAYMENT_AMOUNT_INVALID"
    assert error.details["max_amount_fen"] == MAX_AMOUNT_FEN
    assert error.details["field"] == "amount_due_fen"


# ---------------------------------------------------------------------------
# audit columns are VARCHAR(64): a long actor header must not become a 500
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("length,expected", [(64, 201), (65, 422), (300, 422)])
def test_actor_id_header_length_is_validated(client, today, length, expected):
    response = client.post(
        "/api/crm/contracts",
        headers={"X-Actor-Id": "A" * length},
        json={
            "contract_no": f"ACTOR-{length}",
            "amount_fen": 1000,
            "start_date": today.isoformat(),
            "end_date": today.isoformat(),
        },
    )
    assert response.status_code == expected, response.text
    if expected == 422:
        detail = response.json()["detail"]
        assert detail["code"] == "CRM_ACTOR_ID_INVALID"
        assert detail["details"] == {"max_length": 64, "received_length": length}


# ---------------------------------------------------------------------------
# date-extreme contracts must not overflow date arithmetic
# ---------------------------------------------------------------------------
def test_due_date_window_clamps_at_the_calendar_edges():
    assert due_date_window({"start_date": date.min, "end_date": date.min})[0] == date.min
    assert due_date_window({"start_date": date.max, "end_date": date.max})[1] == date.max


def test_derive_status_handles_a_due_date_at_date_max():
    plan = {"amount_due_fen": 100, "amount_paid_fen": 0, "due_date": date.max, "status": "pending"}
    assert derive_payment_status(plan, date.today(), 7) == "pending"
    overdue_plan = {"amount_due_fen": 100, "amount_paid_fen": 40, "due_date": date.max, "status": "pending"}
    assert derive_payment_status(overdue_plan, date.today(), 7) == "partial"


@pytest.mark.parametrize(
    "start,end,due",
    [
        (date.min, date.min, date.min),
        (date.max, date.max, date.max),
    ],
)
def test_calendar_edge_contract_and_plan_do_not_500(client, start, end, due):
    response = client.post(
        "/api/crm/contracts",
        json={
            "contract_no": f"EDGE-{start.isoformat()}-{end.isoformat()}",
            "amount_fen": 1000,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        },
    )
    assert response.status_code == 201, response.text
    contract_id = response.json()["id"]

    created = create_plans(client, contract_id, [(1, 1000, due)])
    assert created.status_code == 201, created.text
    plan_id = created.json()["items"][0]["id"]

    refreshed = client.post(f"/api/crm/payment-plans/{plan_id}/refresh-status")
    assert refreshed.status_code == 200, refreshed.text
