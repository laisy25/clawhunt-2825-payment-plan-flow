"""Acceptance criterion 4: invoice state machine and invoice_no validation."""

from __future__ import annotations

from datetime import timedelta

from tests.support import assert_error, create_contract, create_plans


def _plan(client, today, *, due_offset_days: int = 30):
    contract = create_contract(client, 100_000)
    created = create_plans(
        client, contract["id"], [(1, 100_000, today + timedelta(days=due_offset_days))]
    )
    assert created.status_code == 201, created.text
    return created.json()["items"][0]


def _invoice(client, plan_id, **payload):
    return client.post(f"/api/crm/payment-plans/{plan_id}/invoice", json=payload)


def test_ac4_full_invoice_lifecycle_and_second_cycle(client, today):
    plan = _plan(client, today)
    plan_id = plan["id"]
    assert plan["invoice_status"] == "not_invoiced"

    applied = _invoice(client, plan_id, action="apply")
    assert applied.status_code == 200, applied.text
    assert applied.json()["invoice_status"] == "applied"

    issued = _invoice(
        client,
        plan_id,
        action="issue",
        invoice_no="12345678",
        invoice_date=today.isoformat(),
    )
    assert issued.status_code == 200, issued.text
    assert issued.json()["invoice_status"] == "invoiced"
    assert issued.json()["invoice_no"] == "12345678"
    assert issued.json()["invoiced_at"] is not None

    reversed_ = _invoice(client, plan_id, action="red_reverse")
    assert reversed_.status_code == 200, reversed_.text
    assert reversed_.json()["invoice_status"] == "red_reversed"
    assert reversed_.json()["invoice_no"] == "12345678"  # kept for the audit trail

    reapplied = _invoice(client, plan_id, action="apply")
    assert reapplied.status_code == 200, reapplied.text
    assert reapplied.json()["invoice_status"] == "applied"
    assert reapplied.json()["invoice_no"] is None  # fresh cycle

    issued_again = _invoice(
        client,
        plan_id,
        action="issue",
        invoice_no="1" * 20,
        invoice_date=(today - timedelta(days=1)).isoformat(),
    )
    assert issued_again.status_code == 200, issued_again.text
    assert issued_again.json()["invoice_status"] == "invoiced"
    assert issued_again.json()["invoice_no"] == "1" * 20


def test_ac4_issue_with_10_digit_invoice_no_returns_422(client, today):
    plan = _plan(client, today)
    _invoice(client, plan["id"], action="apply")

    response = _invoice(
        client,
        plan["id"],
        action="issue",
        invoice_no="1234567890",
        invoice_date=today.isoformat(),
    )
    detail = assert_error(response, 422, "CRM_INVOICE_NO_INVALID")
    assert detail["details"]["allowed_lengths"] == [8, 20]
    assert detail["details"]["received_length"] == 10

    current = client.get(f"/api/crm/payment-plans/{plan['id']}").json()
    assert current["invoice_status"] == "applied"


def test_ac4_issue_accepts_8_and_20_digit_invoice_no(client, today):
    for invoice_no in ("87654321", "9" * 20):
        plan = _plan(client, today)
        _invoice(client, plan["id"], action="apply")
        response = _invoice(
            client,
            plan["id"],
            action="issue",
            invoice_no=invoice_no,
            invoice_date=today.isoformat(),
        )
        assert response.status_code == 200, (invoice_no, response.text)
        assert response.json()["invoice_no"] == invoice_no


def test_ac4_issue_with_invalid_lengths_and_non_digits_returns_422(client, today):
    for invoice_no in ("1234567", "123456789", "12345678901234567890123", "ABCDEFGH", "1234 5678"):
        plan = _plan(client, today)
        _invoice(client, plan["id"], action="apply")
        response = _invoice(
            client,
            plan["id"],
            action="issue",
            invoice_no=invoice_no,
            invoice_date=today.isoformat(),
        )
        assert_error(response, 422, "CRM_INVOICE_NO_INVALID")


def test_ac4_over_long_invoice_no_is_a_domain_error_not_a_body_error(client, today):
    """Any non-8/20-digit value reports CRM_INVOICE_NO_INVALID with its length."""
    plan = _plan(client, today)
    _invoice(client, plan["id"], action="apply")

    response = _invoice(
        client,
        plan["id"],
        action="issue",
        invoice_no="1" * 33,
        invoice_date=today.isoformat(),
    )
    detail = assert_error(response, 422, "CRM_INVOICE_NO_INVALID")
    assert detail["details"]["received_length"] == 33
    assert detail["details"]["allowed_lengths"] == [8, 20]


def test_ac4_issue_requires_invoice_no(client, today):
    plan = _plan(client, today)
    _invoice(client, plan["id"], action="apply")

    response = _invoice(client, plan["id"], action="issue", invoice_date=today.isoformat())
    assert_error(response, 422, "CRM_INVOICE_NO_REQUIRED")


def test_ac4_issue_rejects_future_invoice_date(client, today):
    plan = _plan(client, today)
    _invoice(client, plan["id"], action="apply")

    response = _invoice(
        client,
        plan["id"],
        action="issue",
        invoice_no="12345678",
        invoice_date=(today + timedelta(days=1)).isoformat(),
    )
    detail = assert_error(response, 422, "CRM_INVOICE_DATE_INVALID")
    assert detail["details"]["invoice_date"] == (today + timedelta(days=1)).isoformat()


def test_ac4_issue_from_not_invoiced_returns_409(client, today):
    plan = _plan(client, today)
    response = _invoice(
        client,
        plan["id"],
        action="issue",
        invoice_no="12345678",
        invoice_date=today.isoformat(),
    )
    detail = assert_error(response, 409, "CRM_INVOICE_INVALID_TRANSITION")
    assert detail["details"]["from_status"] == "not_invoiced"
    assert detail["details"]["allowed_actions"] == ["apply"]


def test_ac4_red_reverse_before_issue_returns_409(client, today):
    plan = _plan(client, today)
    _invoice(client, plan["id"], action="apply")

    response = _invoice(client, plan["id"], action="red_reverse")
    detail = assert_error(response, 409, "CRM_INVOICE_INVALID_TRANSITION")
    assert detail["details"]["from_status"] == "applied"
    assert detail["details"]["allowed_actions"] == ["issue"]


def test_ac4_apply_after_issue_returns_409(client, today):
    plan = _plan(client, today)
    _invoice(client, plan["id"], action="apply")
    _invoice(
        client,
        plan["id"],
        action="issue",
        invoice_no="12345678",
        invoice_date=today.isoformat(),
    )

    response = _invoice(client, plan["id"], action="apply")
    detail = assert_error(response, 409, "CRM_INVOICE_INVALID_TRANSITION")
    assert detail["details"]["from_status"] == "invoiced"
    assert detail["details"]["allowed_actions"] == ["red_reverse"]


def test_ac4_double_apply_returns_409(client, today):
    plan = _plan(client, today)
    assert _invoice(client, plan["id"], action="apply").status_code == 200

    response = _invoice(client, plan["id"], action="apply")
    detail = assert_error(response, 409, "CRM_INVOICE_INVALID_TRANSITION")
    assert detail["details"]["from_status"] == "applied"


def test_ac4_issue_after_red_reverse_returns_409(client, today):
    plan = _plan(client, today)
    _invoice(client, plan["id"], action="apply")
    _invoice(
        client,
        plan["id"],
        action="issue",
        invoice_no="12345678",
        invoice_date=today.isoformat(),
    )
    _invoice(client, plan["id"], action="red_reverse")

    response = _invoice(
        client,
        plan["id"],
        action="issue",
        invoice_no="87654321",
        invoice_date=today.isoformat(),
    )
    detail = assert_error(response, 409, "CRM_INVOICE_INVALID_TRANSITION")
    assert detail["details"]["from_status"] == "red_reversed"
    assert detail["details"]["allowed_actions"] == ["apply"]


def test_ac4_unknown_action_returns_422(client, today):
    plan = _plan(client, today)
    response = _invoice(client, plan["id"], action="cancel")
    assert_error(response, 422, "CRM_VALIDATION_ERROR")


def test_ac4_invoice_requires_permission(client, today):
    plan = _plan(client, today)
    response = client.post(
        f"/api/crm/payment-plans/{plan['id']}/invoice",
        json={"action": "apply"},
        headers={"X-Actor-Permissions": ""},
    )
    detail = assert_error(response, 403, "CRM_PERMISSION_DENIED")
    assert detail["details"]["required"] == "crm.payment.invoice"


def test_ac4_invoice_transitions_are_audited(client, today):
    plan = _plan(client, today)
    _invoice(client, plan["id"], action="apply")
    _invoice(
        client,
        plan["id"],
        action="issue",
        invoice_no="12345678",
        invoice_date=today.isoformat(),
    )

    events = client.get(f"/api/crm/payment-plans/{plan['id']}/events").json()["items"]
    invoice_events = [event["event_type"] for event in events if event["event_type"].startswith("invoice_")]
    assert invoice_events == ["invoice_apply", "invoice_issue"]
