"""Domain constants shared by validation, services and tests."""

from __future__ import annotations

# --- derived payment status -------------------------------------------------
STATUS_PENDING = "pending"
STATUS_DUE = "due"
STATUS_PARTIAL = "partial"
STATUS_PAID = "paid"
STATUS_OVERDUE = "overdue"
STATUS_WRITTEN_OFF = "written_off"

PAYMENT_STATUSES: tuple[str, ...] = (
    STATUS_PENDING,
    STATUS_DUE,
    STATUS_PARTIAL,
    STATUS_PAID,
    STATUS_OVERDUE,
    STATUS_WRITTEN_OFF,
)

# --- invoice status ---------------------------------------------------------
INVOICE_NOT_INVOICED = "not_invoiced"
INVOICE_APPLIED = "applied"
INVOICE_INVOICED = "invoiced"
INVOICE_RED_REVERSED = "red_reversed"

INVOICE_STATUSES: tuple[str, ...] = (
    INVOICE_NOT_INVOICED,
    INVOICE_APPLIED,
    INVOICE_INVOICED,
    INVOICE_RED_REVERSED,
)

INVOICE_ACTION_APPLY = "apply"
INVOICE_ACTION_ISSUE = "issue"
INVOICE_ACTION_RED_REVERSE = "red_reverse"

INVOICE_ACTIONS: tuple[str, ...] = (
    INVOICE_ACTION_APPLY,
    INVOICE_ACTION_ISSUE,
    INVOICE_ACTION_RED_REVERSE,
)

# invoice state machine: (current_status, action) -> next_status
INVOICE_TRANSITIONS: dict[tuple[str, str], str] = {
    (INVOICE_NOT_INVOICED, INVOICE_ACTION_APPLY): INVOICE_APPLIED,
    (INVOICE_APPLIED, INVOICE_ACTION_ISSUE): INVOICE_INVOICED,
    (INVOICE_INVOICED, INVOICE_ACTION_RED_REVERSE): INVOICE_RED_REVERSED,
    (INVOICE_RED_REVERSED, INVOICE_ACTION_APPLY): INVOICE_APPLIED,
}

# --- grace period -----------------------------------------------------------
DEFAULT_GRACE_DAYS = 7
GRACE_ENV = "CRM_PAYMENT_GRACE_DAYS"

# due_date must fall inside [contract.start_date - 30d, contract.end_date + 90d]
DUE_WINDOW_BEFORE_DAYS = 30
DUE_WINDOW_AFTER_DAYS = 90

# --- storage limits mirrored at the application boundary --------------------
# Money columns are PostgreSQL BIGINT; anything wider must be rejected as a
# request error instead of reaching the driver (which would be a 500).
MAX_AMOUNT_FEN = 9_223_372_036_854_775_807  # 2**63 - 1
# crm_*.created_by / actor_id are VARCHAR(64); a longer X-Actor-Id would blow
# up the INSERT, so the IAM stub validates the header first.
MAX_ACTOR_ID_LEN = 64

# --- permission codes -------------------------------------------------------
PERM_CONTRACT_WRITE = "crm.contract.write"
PERM_PAYMENT_WRITE_OFF = "crm.payment.write_off"
PERM_PAYMENT_INVOICE = "crm.payment.invoice"
PERM_PAYMENT_RECEIVE = "crm.payment.receive"
PERM_PAYMENT_READ = "crm.payment.read"

ALL_PERMISSIONS: frozenset[str] = frozenset(
    {
        PERM_CONTRACT_WRITE,
        PERM_PAYMENT_WRITE_OFF,
        PERM_PAYMENT_INVOICE,
        PERM_PAYMENT_RECEIVE,
        PERM_PAYMENT_READ,
    }
)
