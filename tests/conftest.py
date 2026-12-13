"""Test fixtures: real PostgreSQL, Alembic-migrated schema, HTTP client."""

from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]

# Must be set before the application modules are imported.
# CRM_TEST_DATABASE_URL wins; otherwise an explicitly exported CRM_DATABASE_URL is
# reused (the suite TRUNCATEs the four crm_* tables, so point it at a test database).
TEST_DSN = (
    os.environ.get("CRM_TEST_DATABASE_URL")
    or os.environ.get("CRM_DATABASE_URL")
    or "postgresql+psycopg://postgres@127.0.0.1:5459/crm2825_test"
)
os.environ["CRM_DATABASE_URL"] = TEST_DSN
os.environ.setdefault("CRM_PAYMENT_GRACE_DAYS", "7")
os.environ.setdefault("CRM_REQUIRE_AUTH", "0")

ALL_PERMISSIONS = (
    "crm.contract.write,crm.payment.write_off,crm.payment.invoice,"
    "crm.payment.receive,crm.payment.read"
)

from crm.db import get_engine, reset_engine  # noqa: E402
from crm.main import app  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def migrated_schema():
    """Apply the real Alembic migration once; drop it afterwards."""
    reset_engine()
    cfg = AlembicConfig(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(cfg, "head")
    yield
    reset_engine()


@pytest.fixture(autouse=True)
def clean_tables():
    with get_engine().begin() as conn:
        conn.execute(
            text(
                "TRUNCATE crm_payment_plan_events, crm_payment_receipts, "
                "crm_payment_plans, crm_contracts CASCADE"
            )
        )
    yield


@pytest.fixture
def client() -> TestClient:
    with TestClient(app) as test_client:
        test_client.headers.update(
            {"X-Actor-Id": "pytest-actor", "X-Actor-Permissions": ALL_PERMISSIONS}
        )
        yield test_client


@pytest.fixture
def today() -> date:
    return date.today()


def create_contract(
    client: TestClient,
    amount_fen: int = 100_000,
    *,
    start: date | None = None,
    end: date | None = None,
    contract_no: str | None = None,
) -> dict:
    payload = {
        "contract_no": contract_no or f"C-{uuid.uuid4().hex[:10]}",
        "amount_fen": amount_fen,
        "start_date": (start or date.today() - timedelta(days=90)).isoformat(),
        "end_date": (end or date.today() + timedelta(days=180)).isoformat(),
    }
    response = client.post("/api/crm/contracts", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def create_plans(client: TestClient, contract_id: str, plans: list[tuple[int, int, date]]):
    payload = {
        "plans": [
            {"seq_no": seq, "amount_due_fen": amount, "due_date": due.isoformat()}
            for seq, amount, due in plans
        ]
    }
    return client.post(f"/api/crm/contracts/{contract_id}/payment-plans", json=payload)


def assert_error(response, status_code: int, code: str) -> dict:
    assert response.status_code == status_code, response.text
    body = response.json()
    assert set(body.keys()) == {"detail"}, body
    assert body["detail"]["code"] == code, body
    assert isinstance(body["detail"]["message"], str) and body["detail"]["message"]
    return body["detail"]
