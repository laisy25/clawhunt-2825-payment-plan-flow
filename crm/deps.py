"""S2-IAM integration stub.

Real deployment: the gateway resolves the session, injects
``X-Actor-Id`` / ``X-Org-Id`` / ``X-Actor-Permissions`` and the application only
trusts those headers (never request bodies).  This module is the single
integration point; replacing it does not touch business code.

Dev mode: when ``CRM_REQUIRE_AUTH`` is false (default) a missing
``X-Actor-Id`` is treated as the local operator and a missing permission header
grants every ``crm.*`` permission, so the HTTP demo runs without an IAM.
Set ``CRM_REQUIRE_AUTH=1`` to get 401 for anonymous calls and empty grants.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from fastapi import Depends, Header

from crm.config import settings
from crm.constants import ALL_PERMISSIONS, MAX_ACTOR_ID_LEN
from crm.errors import forbidden, unauthorized, unprocessable


@dataclass(frozen=True)
class Principal:
    actor_id: str
    org_id: uuid.UUID
    site_id: uuid.UUID
    permissions: frozenset[str] = field(default_factory=frozenset)

    def has(self, permission: str) -> bool:
        return permission in self.permissions


def _parse_uuid(value: str | None, fallback: str, field_name: str) -> uuid.UUID:
    raw = value or fallback
    try:
        return uuid.UUID(str(raw))
    except (ValueError, AttributeError, TypeError) as exc:
        raise unauthorized("CRM_INVALID_TENANT_HEADER", f"{field_name} must be a UUID") from exc


def get_principal(
    x_actor_id: str | None = Header(default=None, alias="X-Actor-Id"),
    x_org_id: str | None = Header(default=None, alias="X-Org-Id"),
    x_actor_permissions: str | None = Header(default=None, alias="X-Actor-Permissions"),
) -> Principal:
    anonymous = not x_actor_id
    if anonymous and settings.require_auth:
        raise unauthorized("CRM_UNAUTHENTICATED", "X-Actor-Id is required")

    # The audit columns (created_by / actor_id / written_off_by) are VARCHAR(64);
    # a longer header used to reach the INSERT and answer 500. Reject it here.
    if x_actor_id is not None and len(x_actor_id) > MAX_ACTOR_ID_LEN:
        raise unprocessable(
            "CRM_ACTOR_ID_INVALID",
            f"X-Actor-Id must be at most {MAX_ACTOR_ID_LEN} characters",
            max_length=MAX_ACTOR_ID_LEN,
            received_length=len(x_actor_id),
        )

    if x_actor_permissions is None:
        permissions = frozenset(ALL_PERMISSIONS) if not settings.require_auth else frozenset()
    else:
        permissions = frozenset(
            part.strip() for part in x_actor_permissions.split(",") if part.strip()
        )

    return Principal(
        actor_id=x_actor_id or "dev-operator",
        org_id=_parse_uuid(x_org_id, settings.default_org_id, "X-Org-Id"),
        site_id=_parse_uuid(None, settings.default_site_id, "site_id"),
        permissions=permissions,
    )


def require(permission: str):
    """Dependency factory enforcing one permission code."""

    def _dependency(principal: Principal = Depends(get_principal)) -> Principal:
        if not principal.has(permission):
            raise forbidden(
                "CRM_PERMISSION_DENIED",
                f"permission {permission} is required",
                required=permission,
            )
        return principal

    return _dependency
