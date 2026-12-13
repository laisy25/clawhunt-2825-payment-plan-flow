"""Domain-level (non-HTTP) validation codes and the fixed validation order.

The HTTP layer rejects non-integer money with pydantic ``StrictInt`` before the
domain code runs, so the documented ``CRM_PAYMENT_AMOUNT_NOT_INTEGER`` /
``CRM_PAYMENT_AMOUNT_INVALID`` codes are only reachable by calling the pure
functions directly (day-end batch, scripts, other tickets importing them).
These tests exercise exactly that path.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from crm.errors import PlanValidationError
from crm.validation.payment_plan import validate_plan_set

TODAY = date(2026, 12, 13)


def _contract(amount_fen: int = 100_000) -> dict:
    return {
        "amount_fen": amount_fen,
        "start_date": TODAY - timedelta(days=90),
        "end_date": TODAY + timedelta(days=180),
    }


def _plan(seq_no, amount_due_fen, due_offset_days: int = 30) -> dict:
    return {
        "seq_no": seq_no,
        "amount_due_fen": amount_due_fen,
        "due_date": TODAY + timedelta(days=due_offset_days),
    }


def _raise(contract, plans) -> PlanValidationError:
    with pytest.raises(PlanValidationError) as excinfo:
        validate_plan_set(contract, plans)
    return excinfo.value


def test_pure_float_amount_is_reported_with_field_and_seq_no():
    error = _raise(_contract(), [_plan(1, 100.5)])
    assert error.status_code == 422
    assert error.code == "CRM_PAYMENT_AMOUNT_NOT_INTEGER"
    assert error.details["field"] == "amount_due_fen"
    assert error.details["seq_no"] == 1


def test_pure_bool_amount_is_not_accepted_as_money():
    # bool is a subclass of int in Python; money must still be a real int.
    error = _raise(_contract(), [_plan(1, True)])
    assert error.code == "CRM_PAYMENT_AMOUNT_NOT_INTEGER"


@pytest.mark.parametrize("amount", [0, -1, -100_000])
def test_pure_zero_or_negative_amount_is_invalid(amount):
    error = _raise(_contract(), [_plan(1, amount)])
    assert error.code == "CRM_PAYMENT_AMOUNT_INVALID"
    assert error.details["amount_due_fen"] == amount
    assert error.details["seq_no"] == 1


def test_pure_empty_plan_set_is_rejected():
    error = _raise(_contract(), [])
    assert error.code == "CRM_PAYMENT_PLANS_EMPTY"


def test_pure_sum_error_wins_when_both_sum_and_sequence_are_broken():
    # 60000 + 60000 = 120000 != 100000, and both rows use seq_no 1.
    error = _raise(_contract(100_000), [_plan(1, 60_000), _plan(1, 60_000, 60)])
    assert error.code == "CRM_PAYMENT_SUM_MISMATCH"
    assert error.details["plan_total_fen"] == 120_000
    assert error.details["diff_fen"] == 20_000


def test_pure_sequence_error_surfaces_when_the_sum_still_matches():
    # 50000 + 50000 = 100000 keeps the sum valid, so the duplicate seq_no is next.
    error = _raise(_contract(100_000), [_plan(1, 50_000), _plan(1, 50_000, 60)])
    assert error.code == "CRM_PAYMENT_SEQ_NOT_CONTINUOUS"
    assert error.details["duplicated_seq"] == [1]
    assert error.details["expected_seq"] == [1, 2]
    assert error.details["actual_seq"] == [1, 1]


def test_pure_due_date_order_and_window_are_checked_after_the_sum():
    contract = _contract(100_000)
    decreasing = [
        _plan(1, 50_000, 90),
        _plan(2, 50_000, 30),
    ]
    assert _raise(contract, decreasing).code == "CRM_PAYMENT_DUE_DATE_ORDER"

    out_of_window = [_plan(1, 100_000, 400)]
    error = _raise(contract, out_of_window)
    assert error.code == "CRM_PAYMENT_DUE_DATE_RANGE"
    assert error.details["max_date"] == (contract["end_date"] + timedelta(days=90)).isoformat()


def test_pure_valid_set_passes_without_raising():
    validate_plan_set(
        _contract(100_000),
        [_plan(1, 50_000), _plan(2, 50_000, 60)],
    )
