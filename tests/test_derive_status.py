"""Acceptance criterion 1: derive_payment_status grace boundaries (>=12 cases)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from crm.constants import (
    STATUS_DUE,
    STATUS_OVERDUE,
    STATUS_PAID,
    STATUS_PARTIAL,
    STATUS_PENDING,
    STATUS_WRITTEN_OFF,
)
from crm.validation.payment_plan import PlanLike, derive_payment_status

TODAY = date(2026, 12, 13)
DUE_AMOUNT = 100_000


# (case_id, days_before_today, amount_due_fen, amount_paid_fen, stored_status, grace_days, expected)
CASES = [
    ("pending_future_period", -30, DUE_AMOUNT, 0, STATUS_PENDING, 7, STATUS_PENDING),
    ("due_on_due_date", 0, DUE_AMOUNT, 0, STATUS_PENDING, 7, STATUS_DUE),
    ("due_one_day_after_due_date", 1, DUE_AMOUNT, 0, STATUS_PENDING, 7, STATUS_DUE),
    ("grace_day_6_not_overdue", 6, DUE_AMOUNT, 0, STATUS_PENDING, 7, STATUS_DUE),
    ("grace_day_7_boundary_not_overdue", 7, DUE_AMOUNT, 0, STATUS_PENDING, 7, STATUS_DUE),
    ("grace_day_8_overdue", 8, DUE_AMOUNT, 0, STATUS_PENDING, 7, STATUS_OVERDUE),
    ("long_overdue", 45, DUE_AMOUNT, 0, STATUS_PENDING, 7, STATUS_OVERDUE),
    ("partial_before_due_date", -10, DUE_AMOUNT, 40_000, STATUS_PENDING, 7, STATUS_PARTIAL),
    ("partial_on_due_date", 0, DUE_AMOUNT, 40_000, STATUS_PENDING, 7, STATUS_PARTIAL),
    ("partial_inside_grace", 7, DUE_AMOUNT, 40_000, STATUS_PENDING, 7, STATUS_PARTIAL),
    ("partial_past_grace_is_overdue", 8, DUE_AMOUNT, 40_000, STATUS_PENDING, 7, STATUS_OVERDUE),
    ("one_fen_partial", -5, DUE_AMOUNT, 1, STATUS_PENDING, 7, STATUS_PARTIAL),
    ("paid_in_full_last_month", 31, DUE_AMOUNT, DUE_AMOUNT, STATUS_PENDING, 7, STATUS_PAID),
    ("paid_in_full_today", 0, DUE_AMOUNT, DUE_AMOUNT, STATUS_PENDING, 7, STATUS_PAID),
    ("paid_in_full_future", -20, DUE_AMOUNT, DUE_AMOUNT, STATUS_PENDING, 7, STATUS_PAID),
    ("paid_over_due_amount", 0, DUE_AMOUNT, DUE_AMOUNT + 1, STATUS_PENDING, 7, STATUS_PAID),
    ("written_off_is_sticky_when_unpaid", 100, DUE_AMOUNT, 0, STATUS_WRITTEN_OFF, 7, STATUS_WRITTEN_OFF),
    ("written_off_is_sticky_when_paid", 0, DUE_AMOUNT, DUE_AMOUNT, STATUS_WRITTEN_OFF, 7, STATUS_WRITTEN_OFF),
    ("zero_grace_same_day_due", 0, DUE_AMOUNT, 0, STATUS_PENDING, 0, STATUS_DUE),
    ("zero_grace_next_day_overdue", 1, DUE_AMOUNT, 0, STATUS_PENDING, 0, STATUS_OVERDUE),
    ("custom_grace_3_day_boundary", 3, DUE_AMOUNT, 0, STATUS_PENDING, 3, STATUS_DUE),
    ("custom_grace_3_day_plus_one", 4, DUE_AMOUNT, 0, STATUS_PENDING, 3, STATUS_OVERDUE),
]


@pytest.mark.parametrize("case", CASES, ids=[case[0] for case in CASES])
def test_ac1_derive_payment_status_matrix(case):
    _, days_before, amount_due, amount_paid, stored, grace, expected = case
    plan = PlanLike(
        seq_no=1,
        amount_due_fen=amount_due,
        amount_paid_fen=amount_paid,
        due_date=TODAY - timedelta(days=days_before),
        status=stored,
    )
    assert derive_payment_status(plan, TODAY, grace_days=grace) == expected


def test_ac1_parameter_matrix_has_at_least_12_cases():
    # The ticket requires >=12 parameterized cases; keep the guard honest.
    assert len(CASES) >= 12


def test_ac1_derive_accepts_mapping_and_iso_date():
    plan = {
        "amount_due_fen": 100_000,
        "amount_paid_fen": 0,
        "due_date": TODAY - timedelta(days=9),
        "status": "pending",
    }
    assert derive_payment_status(plan, "2026-12-13", grace_days=7) == STATUS_OVERDUE


def test_ac1_default_grace_comes_from_environment(monkeypatch):
    monkeypatch.setenv("CRM_PAYMENT_GRACE_DAYS", "2")
    plan = PlanLike(seq_no=1, amount_due_fen=DUE_AMOUNT, due_date=TODAY - timedelta(days=2), status="pending")
    assert derive_payment_status(plan, TODAY) == STATUS_DUE
    plan_3 = PlanLike(seq_no=1, amount_due_fen=DUE_AMOUNT, due_date=TODAY - timedelta(days=3), status="pending")
    assert derive_payment_status(plan_3, TODAY) == STATUS_OVERDUE


def test_ac1_default_grace_is_7_days_when_env_missing(monkeypatch):
    monkeypatch.delenv("CRM_PAYMENT_GRACE_DAYS", raising=False)
    on_boundary = PlanLike(
        seq_no=1, amount_due_fen=DUE_AMOUNT, due_date=TODAY - timedelta(days=7), status="pending"
    )
    past_boundary = PlanLike(
        seq_no=1, amount_due_fen=DUE_AMOUNT, due_date=TODAY - timedelta(days=8), status="pending"
    )
    assert derive_payment_status(on_boundary, TODAY) == STATUS_DUE
    assert derive_payment_status(past_boundary, TODAY) == STATUS_OVERDUE
