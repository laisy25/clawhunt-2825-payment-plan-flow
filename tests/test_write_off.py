"""Acceptance criterion 3: write-off is only allowed on overdue periods."""

from __future__ import annotations

from datetime import timedelta

from tests.support import assert_error, create_contract, create_plans


def _plan(client, today, *, due_offset_days: int, amount: int = 100_000):
    contract = create_contract(client, amount)
    created = create_plans(
        client, contract["id"], [(1, amount, today + timedelta(days=due_offset_days))]
    )
    assert created.status_code == 201, created.text
    return created.json()["items"][0]


def test_ac3_write_off_pending_period_returns_409(client, today):
    plan = _plan(client, today, due_offset_days=30)  # due in the future => pending
    assert plan["status"] == "pending"

    response = client.post(
        f"/api/crm/payment-plans/{plan['id']}/write-off", json={"reason": "bad debt review"}
    )
    detail = assert_error(response, 409, "CRM_WRITE_OFF_NOT_ALLOWED")
    assert detail["details"]["current_status"] == "pending"
    assert detail["details"]["required_status"] == "overdue"

    current = client.get(f"/api/crm/payment-plans/{plan['id']}").json()
    assert current["status"] == "pending"
    assert current["written_off_at"] is None


def test_ac3_write_off_overdue_period_sets_written_off(client, today):
    plan = _plan(client, today, due_offset_days=-30)  # 30 days past due => overdue
    assert plan["status"] == "overdue"

    response = client.post(
        f"/api/crm/payment-plans/{plan['id']}/write-off", json={"reason": "customer insolvent"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "written_off"
    assert body["write_off_reason"] == "customer insolvent"
    assert body["written_off_by"] == "pytest-actor"
    assert body["written_off_at"] is not None
    assert body["outstanding_fen"] == 100_000


def test_ac3_partially_paid_past_grace_is_overdue_and_can_be_written_off(client, today):
    plan = _plan(client, today, due_offset_days=-30)
    receipt = client.post(
        f"/api/crm/payment-plans/{plan['id']}/receipts", json={"amount_fen": 40_000}
    )
    assert receipt.status_code == 201, receipt.text
    assert receipt.json()["plan"]["status"] == "overdue"

    response = client.post(
        f"/api/crm/payment-plans/{plan['id']}/write-off", json={"reason": "partial bad debt"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "written_off"
    assert body["amount_paid_fen"] == 40_000
    assert body["outstanding_fen"] == 60_000


def test_ac3_write_off_paid_period_returns_409(client, today):
    plan = _plan(client, today, due_offset_days=-30)
    receipt = client.post(
        f"/api/crm/payment-plans/{plan['id']}/receipts", json={"amount_fen": 100_000}
    )
    assert receipt.status_code == 201, receipt.text
    assert receipt.json()["plan"]["status"] == "paid"

    response = client.post(
        f"/api/crm/payment-plans/{plan['id']}/write-off", json={"reason": "wrong button"}
    )
    detail = assert_error(response, 409, "CRM_WRITE_OFF_NOT_ALLOWED")
    assert detail["details"]["current_status"] == "paid"


def test_ac3_write_off_due_period_returns_409(client, today):
    plan = _plan(client, today, due_offset_days=-1)  # due yesterday, inside grace => due
    assert plan["status"] == "due"

    response = client.post(
        f"/api/crm/payment-plans/{plan['id']}/write-off", json={"reason": "too early"}
    )
    assert_error(response, 409, "CRM_WRITE_OFF_NOT_ALLOWED")


def test_ac3_write_off_requires_reason(client, today):
    plan = _plan(client, today, due_offset_days=-30)

    missing = client.post(f"/api/crm/payment-plans/{plan['id']}/write-off", json={})
    assert_error(missing, 422, "CRM_VALIDATION_ERROR")

    blank = client.post(
        f"/api/crm/payment-plans/{plan['id']}/write-off", json={"reason": "   "}
    )
    assert_error(blank, 422, "CRM_VALIDATION_ERROR")


def test_ac3_write_off_requires_permission(client, today):
    plan = _plan(client, today, due_offset_days=-30)
    response = client.post(
        f"/api/crm/payment-plans/{plan['id']}/write-off",
        json={"reason": "no permission"},
        headers={"X-Actor-Permissions": ""},
    )
    detail = assert_error(response, 403, "CRM_PERMISSION_DENIED")
    assert detail["details"]["required"] == "crm.payment.write_off"


def test_ac3_written_off_period_cannot_be_written_off_twice(client, today):
    plan = _plan(client, today, due_offset_days=-30)
    first = client.post(
        f"/api/crm/payment-plans/{plan['id']}/write-off", json={"reason": "first"}
    )
    assert first.status_code == 200

    second = client.post(
        f"/api/crm/payment-plans/{plan['id']}/write-off", json={"reason": "second"}
    )
    detail = assert_error(second, 409, "CRM_WRITE_OFF_NOT_ALLOWED")
    assert detail["details"]["current_status"] == "written_off"


def test_ac3_written_off_status_survives_status_refresh(client, today):
    plan = _plan(client, today, due_offset_days=-30)
    assert client.post(
        f"/api/crm/payment-plans/{plan['id']}/write-off", json={"reason": "archive"}
    ).status_code == 200

    refreshed = client.post(f"/api/crm/payment-plans/{plan['id']}/refresh-status")
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["status"] == "written_off"
    assert refreshed.json()["changed"] is False


def test_ac3_write_off_is_recorded_in_the_event_trail(client, today):
    plan = _plan(client, today, due_offset_days=-30)
    client.post(f"/api/crm/payment-plans/{plan['id']}/write-off", json={"reason": "trail me"})

    events = client.get(f"/api/crm/payment-plans/{plan['id']}/events").json()["items"]
    written = [event for event in events if event["event_type"] == "written_off"]
    assert len(written) == 1
    assert written[0]["to_status"] == "written_off"
    assert written[0]["actor_id"] == "pytest-actor"
    assert written[0]["payload"]["reason"] == "trail me"
