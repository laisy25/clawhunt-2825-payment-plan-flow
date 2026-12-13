"""Environment-only configuration (no secrets in code)."""

from __future__ import annotations

import os

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CRM_", extra="ignore")

    database_url: str = Field(
        default="postgresql+psycopg://postgres@127.0.0.1:5432/crm",
        validation_alias=AliasChoices("CRM_DATABASE_URL", "DATABASE_URL"),
    )
    # S2-IAM stub switch: when true, a request without X-Actor-Id is rejected.
    require_auth: bool = Field(
        default=False,
        validation_alias=AliasChoices("CRM_REQUIRE_AUTH"),
    )
    # Default tenant used by the IAM stub when X-Org-Id is absent.
    default_org_id: str = Field(
        default="00000000-0000-0000-0000-000000000001",
        validation_alias=AliasChoices("CRM_DEFAULT_ORG_ID"),
    )
    default_site_id: str = Field(
        default="00000000-0000-0000-0000-000000000002",
        validation_alias=AliasChoices("CRM_DEFAULT_SITE_ID"),
    )


settings = Settings()


def database_url() -> str:
    """Read the DSN at call time so tests and Alembic can override the env var."""
    return os.environ.get("CRM_DATABASE_URL") or os.environ.get("DATABASE_URL") or settings.database_url
