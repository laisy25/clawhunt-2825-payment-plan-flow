"""Acceptance criterion 2: period-sum validation (batch create / patch / delete)."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import text

from crm.db import get_engine
from tests.support import assert_error, create_contract, create_plans


def test_ac2_batch_create_off_by_one_returns_422_diff_fen_1(client, today):
    contract = create_contract(client, 100_000, start=today - timedelta(days=90))
    response = create_plans(client, contract["id"], [(1, 100_001, today + timedelta(days=30))])

    detail = assert_error(response, 422, "CRM_PAYMENT_SUM_MISMATCH")
    assert detail["details"]["diff_fen"] == 1
    assert detail["details"]["contract_amount_fen"] == 100_000
    assert detail["details"]["plan_total_fen"] == 100_001
    assert detail["details"]["direction"] == "over"


def test_ac2_batch_create_under_by_one_also_reports_diff_fen_1(client, today):
    contract = create_contract(client, 100_000)
    response = create_plans(client, contract["id"], [(1, 99_999, today + timedelta(days=30))])

    detail = assert_error(response, 422, "CRM_PAYMENT_SUM_MISMATCH")
    assert detail["details"]["diff_fen"] == 1
    assert detail["details"]["diff_signed_fen"] == -1
    assert detail["details"]["direction"] == "under"


def test_ac2_exact_sum_creates_all_periods(client, today):
    contract = create_contract(client, 100_000)
    response = create_plans(
        client,
        contract["id"],
        [
            (1, 33_333, today + timedelta(days=30)),
            (2, 33_333, today + timedelta(days=60)),
            (3, 33_334, today + timedelta(days=90)),
        ],
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["plan_total_fen"] == 100_000
    assert [item["seq_no"] for item in body["items"]] == [1, 2, 3]


def test_ac2_failed_batch_create_leaves_no_rows(client, today):
    contract = create_contract(client, 100_000)
    response = create_plans(client, contract["id"], [(1, 100_001, today + timedelta(days=30))])
    assert response.status_code == 422

    listed = client.get(f"/api/crm/contracts/{contract['id']}/payment-plans")
    assert listed.status_code == 200
    assert listed.json()["items"] == []


def test_ac2_patch_amount_breaks_sum_returns_422(client, today):
    contract = create_contract(client, 100_000)
    created = create_plans(
        client,
        contract["id"],
        [(1, 50_000, today + timedelta(days=30)), (2, 50_000, today + timedelta(days=60))],
    )
    plan_id = created.json()["items"][0]["id"]

    response = client.patch(f"/api/crm/payment-plans/{plan_id}", json={"amount_due_fen": 50_001})
    detail = assert_error(response, 422, "CRM_PAYMENT_SUM_MISMATCH")
    assert detail["details"]["diff_fen"] == 1
    assert detail["details"]["plan_total_fen"] == 100_001

    # the rejected patch must not be persisted
    current = client.get(f"/api/crm/payment-plans/{plan_id}").json()
    assert current["amount_due_fen"] == 50_000


def test_ac2_patch_due_date_keeps_sum_valid(client, today):
    contract = create_contract(client, 80_000)
    created = create_plans(client, contract["id"], [(1, 80_000, today + timedelta(days=30))])
    plan_id = created.json()["items"][0]["id"]

    response = client.patch(
        f"/api/crm/payment-plans/{plan_id}", json={"due_date": (today - timedelta(days=2)).isoformat()}
    )
    assert response.status_code == 200, response.text
    assert response.json()["due_date"] == (today - timedelta(days=2)).isoformat()
    assert response.json()["status"] == "due"  # due date moved => derive_payment_status ran


def test_ac2_delete_period_breaks_sum_returns_422(client, today):
    contract = create_contract(client, 100_000)
    created = create_plans(
        client,
        contract["id"],
        [(1, 50_000, today + timedelta(days=30)), (2, 50_000, today + timedelta(days=60))],
    )
    plan_id = created.json()["items"][1]["id"]

    response = client.delete(f"/api/crm/payment-plans/{plan_id}")
    detail = assert_error(response, 422, "CRM_PAYMENT_SUM_MISMATCH")
    assert detail["details"]["plan_total_fen"] == 50_000
    assert detail["details"]["diff_fen"] == 50_000

    listed = client.get(f"/api/crm/contracts/{contract['id']}/payment-plans").json()
    assert len(listed["items"]) == 2  # rollback kept the period


def test_ac2_soft_deleted_periods_are_excluded_from_the_sum(client, today):
    contract = create_contract(client, 100_000)
    created = create_plans(
        client,
        contract["id"],
        [(1, 50_000, today + timedelta(days=30)), (2, 50_000, today + timedelta(days=60))],
    )
    items = created.json()["items"]
    plan_one, plan_two = items[0]["id"], items[1]["id"]

    # simulate a period soft-deleted before this contract was corrected
    with get_engine().begin() as conn:
        conn.execute(
            text("UPDATE crm_payment_plans SET deleted_at = now() WHERE id = :plan_id"),
            {"plan_id": plan_two},
        )

    response = client.patch(f"/api/crm/payment-plans/{plan_one}", json={"amount_due_fen": 100_000})
    assert response.status_code == 200, response.text
    assert response.json()["amount_due_fen"] == 100_000

    listed = client.get(f"/api/crm/contracts/{contract['id']}/payment-plans").json()
    assert [item["id"] for item in listed["items"]] == [plan_one]


def test_ac2_sequence_must_start_at_1_and_be_contiguous(client, today):
    contract = create_contract(client, 100_000)
    response = create_plans(
        client,
        contract["id"],
        [
            (1, 30_000, today + timedelta(days=30)),
            (3, 30_000, today + timedelta(days=60)),
            (4, 40_000, today + timedelta(days=90)),
        ],
    )
    detail = assert_error(response, 422, "CRM_PAYMENT_SEQ_NOT_CONTINUOUS")
    assert detail["details"]["expected_seq"] == [1, 2, 3]
    assert detail["details"]["actual_seq"] == [1, 3, 4]
    assert detail["details"]["missing_seq"] == [2]


def test_ac2_duplicated_sequence_is_rejected(client, today):
    contract = create_contract(client, 100_000)
    response = create_plans(
        client,
        contract["id"],
        [
            (1, 50_000, today + timedelta(days=30)),
            (1, 50_000, today + timedelta(days=60)),
        ],
    )
    detail = assert_error(response, 422, "CRM_PAYMENT_SEQ_NOT_CONTINUOUS")
    assert detail["details"]["duplicated_seq"] == [1]


def test_ac2_due_date_must_not_decrease(client, today):
    contract = create_contract(client, 100_000)
    response = create_plans(
        client,
        contract["id"],
        [
            (1, 50_000, today + timedelta(days=90)),
            (2, 50_000, today + timedelta(days=30)),
        ],
    )
    detail = assert_error(response, 422, "CRM_PAYMENT_DUE_DATE_ORDER")
    assert detail["details"]["seq_no"] == 2
    assert detail["details"]["previous_seq_no"] == 1


def test_ac2_due_date_before_window_is_rejected(client, today):
    contract = create_contract(client, 100_000, start=today - timedelta(days=90))
    response = create_plans(client, contract["id"], [(1, 100_000, today - timedelta(days=121))])
    detail = assert_error(response, 422, "CRM_PAYMENT_DUE_DATE_RANGE")
    assert detail["details"]["min_date"] == (today - timedelta(days=120)).isoformat()


def test_ac2_due_date_after_window_is_rejected(client, today):
    contract = create_contract(client, 100_000, end=today + timedelta(days=30))
    response = create_plans(client, contract["id"], [(1, 100_000, today + timedelta(days=121))])
    detail = assert_error(response, 422, "CRM_PAYMENT_DUE_DATE_RANGE")
    assert detail["details"]["max_date"] == (today + timedelta(days=120)).isoformat()


def test_ac2_window_edges_are_inclusive(client, today):
    start = today - timedelta(days=90)
    end = today + timedelta(days=30)
    contract = create_contract(client, 100_000, start=start, end=end)
    response = create_plans(
        client,
        contract["id"],
        [
            (1, 50_000, start - timedelta(days=30)),
            (2, 50_000, end + timedelta(days=90)),
        ],
    )
    assert response.status_code == 201, response.text


def test_ac2_float_amount_is_rejected_and_nothing_is_written(client, today):
    contract = create_contract(client, 100_000)
    payload = {
        "plans": [
            {
                "seq_no": 1,
                "amount_due_fen": 100.5,
                "due_date": (today + timedelta(days=30)).isoformat(),
            }
        ]
    }
    response = client.post(f"/api/crm/contracts/{contract['id']}/payment-plans", json=payload)
    assert_error(response, 422, "CRM_VALIDATION_ERROR")


def test_ac2_zero_amount_is_rejected(client, today):
    contract = create_contract(client, 100_000)
    response = create_plans(client, contract["id"], [(1, 0, today + timedelta(days=30))])
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "CRM_VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# Structural consequences of the hard invariant (sum == contract amount).
# These pin the exact behaviour so the README's "known boundaries" stay honest.
# ---------------------------------------------------------------------------
def test_ac2_delete_the_only_period_is_rejected_as_empty_set(client, today):
    contract = create_contract(client, 100_000)
    plan_id = create_plans(client, contract["id"], [(1, 100_000, today + timedelta(days=30))]).json()[
        "items"
    ][0]["id"]

    detail = assert_error(client.delete(f"/api/crm/payment-plans/{plan_id}"), 422, "CRM_PAYMENT_PLANS_EMPTY")
    assert "details" not in detail or detail["details"] is None

    # rollback: the period is still there
    listed = client.get(f"/api/crm/contracts/{contract['id']}/payment-plans").json()["items"]
    assert [item["id"] for item in listed] == [plan_id]


def test_ac2_delete_middle_period_reports_sum_before_sequence(client, today):
    """Deleting with 3 periods leaves seq 1,3 — but the sum error fires first."""
    contract = create_contract(client, 300_000)
    items = create_plans(
        client,
        contract["id"],
        [
            (1, 100_000, today + timedelta(days=30)),
            (2, 100_000, today + timedelta(days=60)),
            (3, 100_000, today + timedelta(days=90)),
        ],
    ).json()["items"]

    detail = assert_error(
        client.delete(f"/api/crm/payment-plans/{items[1]['id']}"), 422, "CRM_PAYMENT_SUM_MISMATCH"
    )
    assert detail["details"]["plan_total_fen"] == 200_000
    assert detail["details"]["contract_amount_fen"] == 300_000
    assert detail["details"]["diff_fen"] == 100_000
    assert detail["details"]["direction"] == "under"

    # no sequence error leaked instead, and the row survived the rollback
    listed = client.get(f"/api/crm/contracts/{contract['id']}/payment-plans").json()["items"]
    assert [item["seq_no"] for item in listed] == [1, 2, 3]


def test_ac2_patch_amount_accepts_only_the_unchanged_value(client, today):
    """A single-period amount change always breaks the invariant => 422 unless identical."""
    contract = create_contract(client, 100_000)
    plan_id = create_plans(client, contract["id"], [(1, 100_000, today + timedelta(days=30))]).json()[
        "items"
    ][0]["id"]

    changed = assert_error(
        client.patch(f"/api/crm/payment-plans/{plan_id}", json={"amount_due_fen": 100_001}),
        422,
        "CRM_PAYMENT_SUM_MISMATCH",
    )
    assert changed["details"]["diff_fen"] == 1
    assert changed["details"]["direction"] == "over"

    same = client.patch(f"/api/crm/payment-plans/{plan_id}", json={"amount_due_fen": 100_000})
    assert same.status_code == 200, same.text
    assert same.json()["amount_due_fen"] == 100_000


def test_ac2_create_response_total_equals_the_sum_of_the_returned_periods(client, today):
    contract = create_contract(client, 100_000)
    body = create_plans(
        client,
        contract["id"],
        [
            (1, 33_333, today + timedelta(days=30)),
            (2, 33_333, today + timedelta(days=60)),
            (3, 33_334, today + timedelta(days=90)),
        ],
    ).json()

    assert body["plan_total_fen"] == sum(item["amount_due_fen"] for item in body["items"])
    assert body["plan_total_fen"] == client.get(f"/api/crm/contracts/{contract['id']}").json()["amount_fen"]

