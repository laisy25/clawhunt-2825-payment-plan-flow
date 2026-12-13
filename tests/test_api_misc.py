"""Cross-cutting HTTP behaviour: envelope, receipts, refresh, IAM stub."""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import text

from crm.config import settings
from crm.db import get_engine
from tests.support import assert_error, create_contract, create_plans


def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_error_envelope_for_unknown_contract(client):
    response = client.get(f"/api/crm/contracts/{uuid.uuid4()}")
    detail = assert_error(response, 404, "CRM_CONTRACT_NOT_FOUND")
    assert "contract_id" in detail["details"]


def test_batch_create_twice_revalidates_the_resulting_set(client, today):
    contract = create_contract(client, 100_000)
    assert create_plans(client, contract["id"], [(1, 100_000, today + timedelta(days=30))]).status_code == 201

    again = create_plans(client, contract["id"], [(2, 100_000, today + timedelta(days=60))])
    detail = assert_error(again, 422, "CRM_PAYMENT_SUM_MISMATCH")
    assert detail["details"]["plan_total_fen"] == 200_000
    assert detail["details"]["contract_amount_fen"] == 100_000

    listed = client.get(f"/api/crm/contracts/{contract['id']}/payment-plans").json()
    assert len(listed["items"]) == 1


def test_duplicate_contract_no_returns_409(client):
    contract = create_contract(client, 100_000, contract_no="C-DUP-001")
    response = client.post(
        "/api/crm/contracts",
        json={
            "contract_no": contract["contract_no"],
            "amount_fen": 100_000,
            "start_date": contract["start_date"],
            "end_date": contract["end_date"],
        },
    )
    assert_error(response, 409, "CRM_CONTRACT_NO_DUPLICATE")


def test_receipt_partial_then_full_derives_status(client, today):
    contract = create_contract(client, 100_000)
    plan = create_plans(
        client, contract["id"], [(1, 100_000, today + timedelta(days=30))]
    ).json()["items"][0]

    partial = client.post(
        f"/api/crm/payment-plans/{plan['id']}/receipts", json={"amount_fen": 30_000}
    )
    assert partial.status_code == 201, partial.text
    assert partial.json()["plan"]["status"] == "partial"
    assert partial.json()["plan"]["amount_paid_fen"] == 30_000

    full = client.post(
        f"/api/crm/payment-plans/{plan['id']}/receipts", json={"amount_fen": 70_000}
    )
    assert full.status_code == 201, full.text
    assert full.json()["plan"]["status"] == "paid"
    assert full.json()["plan"]["outstanding_fen"] == 0


def test_receipt_overpay_returns_422(client, today):
    contract = create_contract(client, 100_000)
    plan = create_plans(
        client, contract["id"], [(1, 100_000, today + timedelta(days=30))]
    ).json()["items"][0]

    response = client.post(
        f"/api/crm/payment-plans/{plan['id']}/receipts", json={"amount_fen": 100_001}
    )
    detail = assert_error(response, 422, "CRM_PAYMENT_OVERPAY")
    assert detail["details"]["outstanding_fen"] == 100_000


def test_receipt_on_written_off_period_returns_409(client, today):
    contract = create_contract(client, 100_000)
    plan = create_plans(
        client, contract["id"], [(1, 100_000, today - timedelta(days=30))]
    ).json()["items"][0]
    assert client.post(
        f"/api/crm/payment-plans/{plan['id']}/write-off", json={"reason": "closed"}
    ).status_code == 200

    response = client.post(
        f"/api/crm/payment-plans/{plan['id']}/receipts", json={"amount_fen": 1_000}
    )
    assert_error(response, 409, "CRM_PAYMENT_PLAN_WRITTEN_OFF")


def test_refresh_status_picks_up_a_stale_row(client, today):
    contract = create_contract(client, 100_000)
    plan = create_plans(
        client, contract["id"], [(1, 100_000, today - timedelta(days=30))]
    ).json()["items"][0]

    # simulate a row the day-end job has not touched yet
    with get_engine().begin() as conn:
        conn.execute(
            text("UPDATE crm_payment_plans SET status = 'pending' WHERE id = :plan_id"),
            {"plan_id": plan["id"]},
        )

    response = client.post(f"/api/crm/payment-plans/{plan['id']}/refresh-status")
    assert response.status_code == 200, response.text
    assert response.json()["previous_status"] == "pending"
    assert response.json()["status"] == "overdue"
    assert response.json()["changed"] is True


def test_contract_refresh_statuses_uses_the_same_function(client, today):
    contract = create_contract(client, 200_000)
    created = create_plans(
        client,
        contract["id"],
        [
            (1, 100_000, today - timedelta(days=30)),
            (2, 100_000, today + timedelta(days=30)),
        ],
    )
    assert created.status_code == 201, created.text

    with get_engine().begin() as conn:
        conn.execute(
            text("UPDATE crm_payment_plans SET status = 'pending' WHERE contract_id = :contract_id"),
            {"contract_id": contract["id"]},
        )

    response = client.post(f"/api/crm/contracts/{contract['id']}/payment-plans/refresh-statuses")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["checked"] == 2
    assert body["changed"] == 1
    assert {item["status"] for item in body["items"]} == {"overdue", "pending"}


def test_org_isolation_hides_other_tenants(client, today):
    contract = create_contract(client, 100_000)
    other_org = str(uuid.uuid4())
    response = client.get(
        f"/api/crm/contracts/{contract['id']}", headers={"X-Org-Id": other_org}
    )
    assert_error(response, 404, "CRM_CONTRACT_NOT_FOUND")


def test_require_auth_switch_returns_401(client, monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    response = client.get("/healthz", headers={"X-Actor-Id": ""})
    # healthz has no IAM dependency; a business endpoint must reject anonymous calls
    protected = client.get("/api/crm/payment-plans", headers={"X-Actor-Id": ""})
    assert response.status_code == 200
    assert_error(protected, 401, "CRM_UNAUTHENTICATED")


def test_contract_detail_returns_plan_total(client, today):
    contract = create_contract(client, 90_000)
    create_plans(
        client,
        contract["id"],
        [
            (1, 30_000, today + timedelta(days=30)),
            (2, 60_000, today + timedelta(days=60)),
        ],
    )
    body = client.get(f"/api/crm/contracts/{contract['id']}").json()
    assert body["plan_total_fen"] == 90_000
    assert body["plan_count"] == 2
    assert [plan["seq_no"] for plan in body["plans"]] == [1, 2]
    # both sides of the invariant: the reported total is the actual sum of the rows
    assert body["plan_total_fen"] == sum(plan["amount_due_fen"] for plan in body["plans"])
    assert body["plan_total_fen"] == body["amount_fen"]


def test_contract_creation_honours_an_explicit_site_id(client):
    site_id = str(uuid.uuid4())
    response = client.post(
        "/api/crm/contracts",
        json={
            "contract_no": f"C-SITE-{uuid.uuid4().hex[:8]}",
            "amount_fen": 10_000,
            "start_date": "2026-09-01",
            "end_date": "2026-12-31",
            "site_id": site_id,
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["site_id"] == site_id


def test_contract_creation_rejects_a_non_uuid_site_id(client):
    response = client.post(
        "/api/crm/contracts",
        json={
            "contract_no": f"C-SITE-BAD-{uuid.uuid4().hex[:8]}",
            "amount_fen": 10_000,
            "start_date": "2026-09-01",
            "end_date": "2026-12-31",
            "site_id": "not-a-uuid",
        },
    )
    assert_error(response, 422, "CRM_VALIDATION_ERROR")
