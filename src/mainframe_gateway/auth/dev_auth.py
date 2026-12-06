"""Local development authentication. Never reachable in production.

This exists so ``make lab-smoke`` and the README walkthrough work without an
identity provider. It is a genuinely separate verifier with its own secret and
its own algorithm, so the production path cannot be weakened to accommodate
it: :mod:`config.settings` refuses to put an HMAC algorithm in
``oidc_algorithms`` at all, and ``production_problems()`` refuses to start a
production deployment with ``dev_auth_enabled`` on.

The tokens it issues are real JWTs, so the lab exercises the same request
shape, the same header and the same scope checks as production.
"""

from __future__ import annotations

import datetime as _dt
import uuid

import jwt

from mainframe_gateway.auth.identity import Principal, _scopes_from
from mainframe_gateway.config.settings import Environment, Settings
from mainframe_gateway.models.errors import (
    AuthenticationError,
    AuthorizationError,
    ErrorCode,
)

_ALGORITHM = "HS256"


class DevTokenService:
    """Issues and verifies development tokens."""

    def __init__(self, settings: Settings) -> None:
        if settings.dev_auth_enabled and settings.environment is Environment.PRODUCTION:
            raise RuntimeError(
                "development authentication cannot be enabled in a production environment"
            )
        self._settings = settings

    @property
    def enabled(self) -> bool:
        s = self._settings
        return bool(
            s.dev_auth_enabled and s.dev_auth_secret and s.environment is not Environment.PRODUCTION
        )

    def issue(
        self,
        *,
        subject: str,
        tenant: str,
        scopes: list[str],
        lifetime_seconds: int = 3600,
    ) -> str:
        if not self.enabled:
            raise RuntimeError("development authentication is not enabled")
        now = _dt.datetime.now(_dt.UTC)
        claims = {
            "iss": self._settings.dev_auth_issuer,
            "aud": self._settings.dev_auth_audience,
            "sub": subject,
            self._settings.oidc_tenant_claim: tenant,
            "scope": " ".join(scopes),
            "iat": int(now.timestamp()),
            "nbf": int(now.timestamp()),
            "exp": int((now + _dt.timedelta(seconds=lifetime_seconds)).timestamp()),
            "jti": uuid.uuid4().hex,
            "token_use": "access",
        }
        assert self._settings.dev_auth_secret is not None  # noqa: S101 - implied by enabled
        return jwt.encode(claims, self._settings.dev_auth_secret, algorithm=_ALGORITHM)

    def verify(self, token: str) -> Principal:
        if not self.enabled:
            raise AuthenticationError(
                ErrorCode.UNAUTHENTICATED, "development authentication is not enabled"
            )
        settings = self._settings
        assert settings.dev_auth_secret is not None  # noqa: S101
        try:
            claims = jwt.decode(
                token,
                settings.dev_auth_secret,
                algorithms=[_ALGORITHM],
                audience=settings.dev_auth_audience,
                issuer=settings.dev_auth_issuer,
                options={"require": ["exp", "iss", "sub"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationError(ErrorCode.TOKEN_EXPIRED, "development token expired") from exc
        except jwt.PyJWTError as exc:
            raise AuthenticationError(
                ErrorCode.TOKEN_INVALID, f"development token rejected: {exc}"
            ) from exc

        tenant = claims.get(settings.oidc_tenant_claim)
        if not isinstance(tenant, str) or not tenant:
            raise AuthenticationError(ErrorCode.TOKEN_INVALID, "development token has no tenant")

        scopes = _scopes_from(claims)
        missing = [s for s in settings.oidc_required_scopes if s not in scopes]
        if missing:
            raise AuthorizationError(
                ErrorCode.INSUFFICIENT_SCOPE,
                f"token is missing required scope(s): {', '.join(missing)}",
            )

        return Principal(
            subject=str(claims["sub"]),
            tenant=tenant,
            scopes=frozenset(scopes),
            issuer=str(claims.get("iss", "")),
            token_id=claims.get("jti"),
            expires_at=_dt.datetime.fromtimestamp(float(claims["exp"]), _dt.UTC),
            auth_method="development",
        )
