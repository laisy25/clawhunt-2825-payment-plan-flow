"""Request/response schemas (pydantic v2). Money is strict integer fen."""

from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from crm.constants import MAX_AMOUNT_FEN

InvoiceAction = Literal["apply", "issue", "red_reverse"]


class ContractCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contract_no: str = Field(min_length=1, max_length=64)
    # ``le`` keeps the value inside BIGINT so an oversized amount is a readable
    # 422 instead of a driver "bigint out of range" 500.
    amount_fen: StrictInt = Field(gt=0, le=MAX_AMOUNT_FEN)
    start_date: date
    end_date: date
    # Optional site override; falls back to the IAM-stub default when omitted.
    # Typed as UUID so a malformed value is a readable 422 instead of a 500.
    site_id: UUID | None = None

    def model_post_init(self, __context) -> None:  # noqa: D401 - pydantic hook
        if self.end_date < self.start_date:
            raise ValueError("end_date must not be earlier than start_date")


class PlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seq_no: StrictInt = Field(ge=1)
    amount_due_fen: StrictInt = Field(gt=0, le=MAX_AMOUNT_FEN)
    due_date: date


class PlanBatchCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plans: list[PlanIn] = Field(min_length=1)


class PlanPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_due_fen: StrictInt | None = Field(default=None, gt=0, le=MAX_AMOUNT_FEN)
    due_date: date | None = None


class ReceiptCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_fen: StrictInt = Field(gt=0, le=MAX_AMOUNT_FEN)
    received_on: date | None = None
    note: str | None = Field(default=None, max_length=500)


class WriteOffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("reason must not be blank")
        return value.strip()


class InvoiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: InvoiceAction
    # No max_length here on purpose: any non-8/20-digit value must be reported by
    # the domain rule as CRM_INVOICE_NO_INVALID (with received_length), not as a
    # generic body-validation error.
    invoice_no: str | None = Field(default=None)
    invoice_date: date | None = None


class RefreshResult(BaseModel):
    checked: int
    changed: int
    items: list[dict]
