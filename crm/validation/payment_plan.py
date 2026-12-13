"""Payment-plan validation and status derivation (pure domain logic).

Rules implemented here (ticket S2-CRM-024):

* The sum of ``amount_due_fen`` of all non-deleted periods of one contract must
  equal ``contract.amount_fen``; otherwise 422 ``CRM_PAYMENT_SUM_MISMATCH``
  with ``contract_amount_fen`` / ``plan_total_fen`` / ``diff_fen``.
* Period numbers start at 1 and are contiguous (1..N).
* ``due_date`` is non-decreasing with the period number and lies inside
  ``[contract.start_date - 30d, contract.end_date + 90d]``.
* ``derive_payment_status`` is a pure function of (plan, today, grace_days).

All money is integer fen; this module never uses floats.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Mapping, Sequence

from crm.constants import (
    DEFAULT_GRACE_DAYS,
    DUE_WINDOW_AFTER_DAYS,
    DUE_WINDOW_BEFORE_DAYS,
    GRACE_ENV,
    MAX_AMOUNT_FEN,
    STATUS_DUE,
    STATUS_OVERDUE,
    STATUS_PAID,
    STATUS_PARTIAL,
    STATUS_PENDING,
    STATUS_WRITTEN_OFF,
)
from crm.errors import PlanValidationError

__all__ = [
    "PlanLike",
    "derive_payment_status",
    "payment_grace_days",
    "validate_plan_set",
    "due_date_window",
    "plan_total_fen",
]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
_MISSING = object()


def _get(source: Any, name: str, default: Any = _MISSING) -> Any:
    """Read ``name`` from a mapping or an object (ORM row, dataclass, SimpleNamespace)."""
    if isinstance(source, Mapping):
        if name in source:
            return source[name]
    elif hasattr(source, name):
        return getattr(source, name)
    if default is not _MISSING:
        return default
    raise KeyError(name)


def _as_date(value: Any, field: str = "today") -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:  # pragma: no cover - defensive
            raise ValueError(f"{field} must be an ISO date, got {value!r}") from exc
    raise ValueError(f"{field} must be a date, got {type(value).__name__}")


def payment_grace_days() -> int:
    """Grace days from ``CRM_PAYMENT_GRACE_DAYS`` (default 7), read per call."""
    raw = os.environ.get(GRACE_ENV)
    if raw is None or raw.strip() == "":
        return DEFAULT_GRACE_DAYS
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise RuntimeError(f"{GRACE_ENV} must be an integer number of days, got {raw!r}") from exc
    if value < 0:
        raise RuntimeError(f"{GRACE_ENV} must be >= 0, got {value}")
    return value


@dataclass(frozen=True)
class PlanLike:
    """Minimal projection of a payment plan used by the pure functions."""

    seq_no: int | None
    amount_due_fen: int
    due_date: date
    amount_paid_fen: int = 0
    status: str = STATUS_PENDING


# ---------------------------------------------------------------------------
# status derivation
# ---------------------------------------------------------------------------
def derive_payment_status(plan: Any, today: Any, grace_days: int | None = None) -> str:
    """Derive the payment status of one period.

    Order of the rules (fixed by the ticket):

    1. ``written_off`` stays ``written_off``;
    2. paid amount equals (or exceeds) the amount due -> ``paid``;
    3. ``today > due_date + grace_days`` and not settled -> ``overdue``;
    4. ``0 < paid < due`` -> ``partial``;
    5. ``today >= due_date`` and nothing received -> ``due``;
    6. otherwise -> ``pending``.

    ``plan`` may be any object/mapping exposing ``amount_due_fen``,
    ``amount_paid_fen``, ``due_date`` and ``status``. ``grace_days`` defaults to
    the ``CRM_PAYMENT_GRACE_DAYS`` environment variable (7 when unset).
    """
    status = _get(plan, "status", STATUS_PENDING)
    if status == STATUS_WRITTEN_OFF:
        return STATUS_WRITTEN_OFF

    due = _get(plan, "amount_due_fen")
    paid = _get(plan, "amount_paid_fen", 0)
    due_date = _as_date(_get(plan, "due_date"), "due_date")
    current = _as_date(today)
    grace = payment_grace_days() if grace_days is None else int(grace_days)
    if grace < 0:
        raise ValueError("grace_days must be >= 0")

    if paid >= due:
        return STATUS_PAID
    # Compare with a subtraction so a due_date near date.max cannot overflow
    # (``due_date + timedelta(days=grace)`` raises OverflowError there).
    if (current - due_date).days > grace:
        return STATUS_OVERDUE
    if paid > 0:
        return STATUS_PARTIAL
    if current >= due_date:
        return STATUS_DUE
    return STATUS_PENDING


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------
def due_date_window(contract: Any) -> tuple[date, date]:
    start = _as_date(_get(contract, "start_date"), "start_date")
    end = _as_date(_get(contract, "end_date"), "end_date")
    # Clamp at the calendar edges: ``start - 30d`` / ``end + 90d`` raise
    # OverflowError for year 1 / year 9999 contracts (a 500 without the clamp).
    try:
        lower = start - timedelta(days=DUE_WINDOW_BEFORE_DAYS)
    except OverflowError:
        lower = date.min
    try:
        upper = end + timedelta(days=DUE_WINDOW_AFTER_DAYS)
    except OverflowError:
        upper = date.max
    return (lower, upper)


def plan_total_fen(plans: Iterable[Any]) -> int:
    total = 0
    for plan in plans:
        total += int(_get(plan, "amount_due_fen"))
    return total


def _require_int_fen(value: Any, *, field: str, seq_no: Any = None) -> int:
    # bool is a subclass of int: reject it explicitly, money must be a real int.
    if isinstance(value, bool) or not isinstance(value, int):
        raise PlanValidationError(
            "CRM_PAYMENT_AMOUNT_NOT_INTEGER",
            "amount must be an integer number of fen (float is not allowed)",
            {"field": field, "seq_no": seq_no, "value_repr": repr(value)},
        )
    # The money columns are BIGINT; a wider value must be a request error, not a
    # driver-level "bigint out of range" 500.
    if value > MAX_AMOUNT_FEN:
        raise PlanValidationError(
            "CRM_PAYMENT_AMOUNT_INVALID",
            "amount must not exceed the BIGINT upper bound (9223372036854775807 fen)",
            {
                "field": field,
                "seq_no": seq_no,
                "value_repr": repr(value),
                "max_amount_fen": MAX_AMOUNT_FEN,
            },
        )
    return value


def _require_int_seq(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PlanValidationError(
            "CRM_PAYMENT_SEQ_INVALID",
            "seq_no must be an integer",
            {"seq_no_repr": repr(value)},
        )
    return value


def _validate_amounts(plans: Sequence[Any]) -> None:
    if not plans:
        raise PlanValidationError("CRM_PAYMENT_PLANS_EMPTY", "at least one payment period is required")
    for plan in plans:
        seq_no = _get(plan, "seq_no", None)
        amount = _require_int_fen(_get(plan, "amount_due_fen"), field="amount_due_fen", seq_no=seq_no)
        if amount <= 0:
            raise PlanValidationError(
                "CRM_PAYMENT_AMOUNT_INVALID",
                "amount_due_fen must be greater than 0",
                {"seq_no": seq_no, "amount_due_fen": amount},
            )
        paid_value = _get(plan, "amount_paid_fen", None)
        if paid_value is not None:
            paid = _require_int_fen(paid_value, field="amount_paid_fen", seq_no=seq_no)
            if paid < 0:
                raise PlanValidationError(
                    "CRM_PAYMENT_AMOUNT_INVALID",
                    "amount_paid_fen must be >= 0",
                    {"seq_no": seq_no, "amount_paid_fen": paid},
                )


def _validate_sum(contract_amount_fen: Any, plans: Sequence[Any]) -> None:
    contract_amount = _require_int_fen(contract_amount_fen, field="contract.amount_fen")
    total = plan_total_fen(plans)
    if total == contract_amount:
        return
    diff = total - contract_amount
    raise PlanValidationError(
        "CRM_PAYMENT_SUM_MISMATCH",
        "sum of payment periods does not equal the contract amount",
        {
            "contract_amount_fen": contract_amount,
            "plan_total_fen": total,
            "diff_fen": abs(diff),
            "diff_signed_fen": diff,
            "direction": "over" if diff > 0 else "under",
        },
    )


def _validate_sequence(plans: Sequence[Any]) -> None:
    seqs = [_require_int_seq(_get(plan, "seq_no")) for plan in plans]
    expected = list(range(1, len(seqs) + 1))
    actual = sorted(seqs)
    if actual == expected:
        return
    seen: set[int] = set()
    duplicated: list[int] = []
    for seq in seqs:
        if seq in seen:
            duplicated.append(seq)
        seen.add(seq)
    raise PlanValidationError(
        "CRM_PAYMENT_SEQ_NOT_CONTINUOUS",
        "payment period numbers must start at 1 and be contiguous",
        {
            "expected_seq": expected,
            "actual_seq": actual,
            "missing_seq": [s for s in expected if s not in seen],
            "duplicated_seq": sorted(set(duplicated)),
        },
    )


def _validate_due_dates(plans: Sequence[Any], contract: Any) -> None:
    lower, upper = due_date_window(contract)
    previous: tuple[date, int] | None = None
    ordered = sorted(plans, key=lambda p: _require_int_seq(_get(p, "seq_no")))
    for plan in ordered:
        seq_no = _require_int_seq(_get(plan, "seq_no"))
        due = _as_date(_get(plan, "due_date"), "due_date")
        if due < lower or due > upper:
            raise PlanValidationError(
                "CRM_PAYMENT_DUE_DATE_RANGE",
                "due_date must fall inside [start_date - 30d, end_date + 90d]",
                {
                    "seq_no": seq_no,
                    "due_date": due.isoformat(),
                    "min_date": lower.isoformat(),
                    "max_date": upper.isoformat(),
                },
            )
        if previous is not None and due < previous[0]:
            raise PlanValidationError(
                "CRM_PAYMENT_DUE_DATE_ORDER",
                "due_date must not decrease as the period number increases",
                {
                    "seq_no": seq_no,
                    "due_date": due.isoformat(),
                    "previous_seq_no": previous[1],
                    "previous_due_date": previous[0].isoformat(),
                },
            )
        previous = (due, seq_no)


def validate_plan_set(contract: Any, plans: Sequence[Any]) -> None:
    """Validate the full non-deleted period set of a contract.

    Validation precedence (documented in README): amount types -> sum ->
    sequence -> due-date window/order. Raises :class:`PlanValidationError`
    (HTTP 422) on the first violation.
    """
    _validate_amounts(plans)
    _validate_sum(_get(contract, "amount_fen"), plans)
    _validate_sequence(plans)
    _validate_due_dates(plans, contract)
