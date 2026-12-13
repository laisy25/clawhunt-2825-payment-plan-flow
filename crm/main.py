"""FastAPI application factory and unified error envelope handlers."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from crm.api import router
from crm.errors import ApiError


def _validation_details(exc: RequestValidationError) -> list[dict]:
    items = []
    for error in exc.errors():
        items.append(
            {
                "loc": [str(part) for part in error.get("loc", ())],
                "msg": error.get("msg", ""),
                "type": error.get("type", ""),
            }
        )
    return items


def create_app() -> FastAPI:
    app = FastAPI(
        title="CRM Payment Plan Slice (S2-CRM-024)",
        version="1.0.0",
        description="Payment period sum validation, status derivation, write-off and invoice flow.",
    )

    @app.exception_handler(ApiError)
    async def _api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_body())

    @app.exception_handler(RequestValidationError)
    async def _request_validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "detail": {
                    "code": "CRM_VALIDATION_ERROR",
                    "message": "request payload failed validation",
                    "details": {"errors": _validation_details(exc)},
                }
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": {
                    "code": "CRM_HTTP_ERROR",
                    "message": str(exc.detail),
                }
            },
        )

    app.include_router(router)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict:
        return {"status": "ok"}

    return app


app = create_app()
