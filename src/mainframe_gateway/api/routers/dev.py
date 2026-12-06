"""Development-only endpoints. Absent unless development auth is enabled.

The router is not merely guarded, it is **not mounted** when development
authentication is off, so there is no path to reach it in production and no
handler that has to remember to refuse.
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import Field

from mainframe_gateway.api.dependencies import ComponentsDep
from mainframe_gateway.models.base import ApiModel
from mainframe_gateway.policy.actions import (
    SCOPE_ACTION,
    SCOPE_ADMIN,
    SCOPE_SCREEN_READ,
    SCOPE_SCREEN_WRITE,
    SCOPE_SESSION,
    SCOPE_SUBMIT,
)

router = APIRouter(prefix="/dev", tags=["development"])

DEFAULT_SCOPES = [
    SCOPE_SESSION,
    SCOPE_ACTION,
    SCOPE_SCREEN_READ,
    SCOPE_SCREEN_WRITE,
    SCOPE_SUBMIT,
    SCOPE_ADMIN,
]


class DevTokenRequest(ApiModel):
    subject: str = Field(default="dev-user", max_length=128)
    tenant: str = Field(default="lab", max_length=128)
    scopes: list[str] = Field(default_factory=lambda: list(DEFAULT_SCOPES))
    lifetime_seconds: int = Field(default=3600, ge=60, le=86_400)


class DevTokenResponse(ApiModel):
    access_token: str
    token_type: str = "Bearer"  # noqa: S105 - the scheme name, not a secret
    expires_in: int
    scopes: list[str]
    warning: str = (
        "This token was issued by the gateway's own development signer. It is not an "
        "identity-provider token and this endpoint does not exist in production."
    )


@router.post(
    "/token",
    response_model=DevTokenResponse,
    summary="Issue a development token",
    description="Only mounted when development authentication is enabled.",
)
def issue_token(body: DevTokenRequest, parts: ComponentsDep) -> DevTokenResponse:
    token = parts.dev_tokens.issue(
        subject=body.subject,
        tenant=body.tenant,
        scopes=body.scopes,
        lifetime_seconds=body.lifetime_seconds,
    )
    return DevTokenResponse(
        access_token=token, expires_in=body.lifetime_seconds, scopes=body.scopes
    )
