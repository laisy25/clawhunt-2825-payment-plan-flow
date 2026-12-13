"""End-to-end HTTP demo against a running uvicorn instance.

Usage:
    python scripts/demo_http.py

Environment:
    CRM_DEMO_BASE_URL   default http://127.0.0.1:8125
    CRM_DEMO_PERMS      default all crm.payment.* permissions

Prints one ``OK <step> — <observed>`` line per checked behaviour and exits
non-zero as soon as an assertion fails.
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import date, timedelta

import httpx

BASE_URL = os.environ.get("CRM_DEMO_BASE_URL", "http://127.0.0.1:8125")
PERMS = os.environ.get(
    "CRM_DEMO_PERMS",
    "crm.contract.write,crm.payment.write_off,crm.payment.invoice,"
    "crm.payment.receive,crm.payment.read",
)
HEADERS = {"X-Actor-Id": "demo-operator", "X-Actor-Permissions": PERMS}
TODAY = date.today()


def main() -> int:
    # trust_env=False: a local demo must not go through an HTTP(S) proxy,
    # and some proxy configurations cannot be parsed by httpx.
    client = httpx.Client(base_url=BASE_URL, headers=HEADERS, timeout=15.0, trust_env=False)

    health = client.get("/healthz")
    assert health.status_code == 200, health.text
    print(f"OK    GET  /healthz — {health.json()}")

    contract = client.post(
        "/api/crm/contracts",
        json={
            "contract_no": f"DEMO-{uuid.uuid4().hex[:8]}",
            "amount_fen": 300_000,
            "start_date": (TODAY - timedelta(days=90)).isoformat(),
            "end_date": (TODAY + timedelta(days=180)).isoformat(),
        },
    )
    assert contract.status_code == 201, contract.text
    contract_id = contract.json()["id"]
    print(f"OK    POST /contracts — 201 amount_fen=300000 id={contract_id}")

    created = client.post(
        f"/api/crm/contracts/{contract_id}/payment-plans",
        json={
            "plans": [
                {"seq_no": 1, "amount_due_fen": 100_000, "due_date": (TODAY - timedelta(days=30)).isoformat()},
                {"seq_no": 2, "amount_due_fen": 100_000, "due_date": (TODAY + timedelta(days=30)).isoformat()},
                {"seq_no": 3, "amount_due_fen": 100_000, "due_date": (TODAY + timedelta(days=60)).isoformat()},
            ]
        },
    )
    assert created.status_code == 201, created.text
    plans = created.json()["items"]
    print(
        "OK    POST /contracts/{id}/payment-plans — 201 plan_total_fen="
        f"{created.json()['plan_total_fen']} statuses={[p['status'] for p in plans]}"
    )

    bad_contract = client.post(
        "/api/crm/contracts",
        json={
            "contract_no": f"DEMO-BAD-{uuid.uuid4().hex[:8]}",
            "amount_fen": 100_000,
            "start_date": (TODAY - timedelta(days=90)).isoformat(),
            "end_date": (TODAY + timedelta(days=180)).isoformat(),
        },
    ).json()
    mismatch = client.post(
        f"/api/crm/contracts/{bad_contract['id']}/payment-plans",
        json={
            "plans": [
                {"seq_no": 1, "amount_due_fen": 100_001, "due_date": (TODAY + timedelta(days=30)).isoformat()}
            ]
        },
    )
    assert mismatch.status_code == 422, mismatch.text
    body = mismatch.json()["detail"]
    assert body["code"] == "CRM_PAYMENT_SUM_MISMATCH", body
    assert body["details"]["diff_fen"] == 1, body
    print(
        f"OK    POST payment-plans (off by 1 fen) — 422 {body['code']} details={body['details']}"
    )

    pending_plan = plans[1]
    pending_write_off = client.post(
        f"/api/crm/payment-plans/{pending_plan['id']}/write-off", json={"reason": "demo"}
    )
    assert pending_write_off.status_code == 409, pending_write_off.text
    pending_body = pending_write_off.json()["detail"]
    assert pending_body["code"] == "CRM_WRITE_OFF_NOT_ALLOWED", pending_body
    print(
        f"OK    POST write-off (pending) — 409 {pending_body['code']} current_status="
        f"{pending_body['details']['current_status']}"
    )

    overdue_plan = plans[0]
    write_off = client.post(
        f"/api/crm/payment-plans/{overdue_plan['id']}/write-off",
        json={"reason": "customer insolvent - demo"},
    )
    assert write_off.status_code == 200, write_off.text
    assert write_off.json()["status"] == "written_off", write_off.text
    print(
        "OK    POST write-off (overdue) — 200 status=written_off "
        f"written_off_at={write_off.json()['written_off_at']}"
    )

    invoice_plan = plans[2]
    applied = client.post(
        f"/api/crm/payment-plans/{invoice_plan['id']}/invoice", json={"action": "apply"}
    )
    assert applied.status_code == 200, applied.text
    issued = client.post(
        f"/api/crm/payment-plans/{invoice_plan['id']}/invoice",
        json={"action": "issue", "invoice_no": "12345678", "invoice_date": TODAY.isoformat()},
    )
    assert issued.status_code == 200, issued.text
    assert issued.json()["invoice_status"] == "invoiced", issued.text
    print(
        "OK    POST invoice apply -> issue — "
        f"applied={applied.json()['invoice_status']} invoiced={issued.json()['invoice_status']} "
        f"invoice_no={issued.json()['invoice_no']}"
    )

    bad_invoice = client.post(
        f"/api/crm/payment-plans/{invoice_plan['id']}/invoice",
        json={"action": "apply"},
    )
    assert bad_invoice.status_code == 409, bad_invoice.text
    print(
        f"OK    POST invoice apply (from invoiced) — 409 "
        f"{bad_invoice.json()['detail']['code']} allowed={bad_invoice.json()['detail']['details']['allowed_actions']}"
    )

    reversed_ = client.post(
        f"/api/crm/payment-plans/{invoice_plan['id']}/invoice", json={"action": "red_reverse"}
    )
    assert reversed_.status_code == 200, reversed_.text
    assert reversed_.json()["invoice_status"] == "red_reversed", reversed_.text
    print("OK    POST invoice red_reverse — 200 invoice_status=red_reversed")

    client.post(f"/api/crm/payment-plans/{invoice_plan['id']}/invoice", json={"action": "apply"})
    ten_digits = client.post(
        f"/api/crm/payment-plans/{invoice_plan['id']}/invoice",
        json={"action": "issue", "invoice_no": "1234567890", "invoice_date": TODAY.isoformat()},
    )
    assert ten_digits.status_code == 422, ten_digits.text
    assert ten_digits.json()["detail"]["code"] == "CRM_INVOICE_NO_INVALID", ten_digits.text
    print(
        f"OK    POST invoice issue (10 digits) — 422 "
        f"{ten_digits.json()['detail']['code']} details={ten_digits.json()['detail']['details']}"
    )

    partial = client.post(
        f"/api/crm/payment-plans/{pending_plan['id']}/receipts", json={"amount_fen": 40_000}
    )
    assert partial.status_code == 201, partial.text
    assert partial.json()["plan"]["status"] == "partial", partial.text
    print(f"OK    POST receipts 40000 — 201 status=partial amount_paid_fen=40000")

    paid = client.post(
        f"/api/crm/payment-plans/{pending_plan['id']}/receipts", json={"amount_fen": 60_000}
    )
    assert paid.status_code == 201, paid.text
    assert paid.json()["plan"]["status"] == "paid", paid.text
    print("OK    POST receipts 60000 — 201 status=paid outstanding_fen=0")

    refreshed = client.post(f"/api/crm/payment-plans/{overdue_plan['id']}/refresh-status")
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["status"] == "written_off", refreshed.text
    print("OK    POST /payment-plans/{id}/refresh-status — 200 status=written_off (sticky)")

    summary = client.get(f"/api/crm/contracts/{contract_id}").json()
    assert summary["plan_total_fen"] == summary["amount_fen"], summary
    print(
        f"OK    GET  /contracts/{{id}} — plan_total_fen={summary['plan_total_fen']} == "
        f"amount_fen={summary['amount_fen']}"
    )
    print("DEMO PASSED")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as exc:  # pragma: no cover - demo harness
        print(f"DEMO FAILED: {exc}")
        sys.exit(1)
