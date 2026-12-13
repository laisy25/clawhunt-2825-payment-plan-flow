"""Unified error envelope: ``{"detail": {"code", "message", "details"}}``."""

from __future__ import annotations

from typing import Any


class ApiError(Exception):
    """Business error carrying an HTTP status, a stable code and optional details."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details

    def to_body(self) -> dict[str, Any]:
        detail: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            detail["details"] = self.details
        return {"detail": detail}


class PlanValidationError(ApiError):
    """422 raised by ``crm.validation.payment_plan`` (no FastAPI import there)."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(422, code, message, details)


def not_found(code: str, message: str, **details: Any) -> ApiError:
    return ApiError(404, code, message, details or None)


def conflict(code: str, message: str, **details: Any) -> ApiError:
    return ApiError(409, code, message, details or None)


def unprocessable(code: str, message: str, **details: Any) -> ApiError:
    return ApiError(422, code, message, details or None)


def forbidden(code: str, message: str, **details: Any) -> ApiError:
    return ApiError(403, code, message, details or None)


def unauthorized(code: str, message: str, **details: Any) -> ApiError:
    return ApiError(401, code, message, details or None)
