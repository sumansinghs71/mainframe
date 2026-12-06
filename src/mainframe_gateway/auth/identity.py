"""OAuth 2.0 / OIDC resource-server token verification.

A resource server has one job: decide whether a bearer token was issued by an
issuer this deployment trusts, for this audience, and has not expired. Most of
the ways that goes wrong are in this file's refusals rather than its
acceptances:

* The JWKS endpoint comes from **configuration**, never from a claim in the
  token being verified. A token that could name its own key source is not a
  token, it is a request to be trusted.
* ``alg`` is checked against an allowlist before verification, and the
  allowlist cannot contain ``none`` or an HMAC family -- :mod:`config.settings`
  refuses to construct those. Accepting both RS256 and HS256 is the classic
  key-confusion hole, where an attacker re-signs with the public key as the
  shared secret.
* The key is chosen by ``kid`` from the fetched set. A token whose ``kid`` is
  unknown is refused rather than tried against every key.
* ``iss`` must equal the configured issuer exactly. Prefix or suffix matching
  lets ``https://evil.example/trusted-issuer`` through.
* ``aud`` must contain the configured audience, so a token minted for a
  different service in the same identity provider does not work here.
"""

from __future__ import annotations

import datetime as _dt
import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from jwt import PyJWKSet

from mainframe_gateway.config.settings import Settings
from mainframe_gateway.models.errors import (
    AuthenticationError,
    AuthorizationError,
    ErrorCode,
)


@dataclass(frozen=True, slots=True)
class Principal:
    """A verified caller.

    ``tenant`` and ``subject`` come from the verified token and nowhere else.
    There is no code path by which a request body or header can assert either:
    a client that sends ``userId`` in a payload is sending a value that is
    read as data, never as identity.
    """

    subject: str
    tenant: str
    scopes: frozenset[str]
    issuer: str
    token_id: str | None
    expires_at: _dt.datetime
    auth_method: str
    assurance_level: str | None = None

    def require_scope(self, scope: str) -> None:
        if scope not in self.scopes:
            raise AuthorizationError(
                ErrorCode.INSUFFICIENT_SCOPE,
                f"token is missing the {scope} scope",
            )

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


class _JwksCache:
    """A time-bounded JWKS cache keyed by the configured URL.

    Refetching on every request makes the identity provider a hot dependency
    and a denial-of-service lever; never refetching makes key rotation an
    outage. A short TTL plus one forced refresh on an unknown ``kid`` covers
    rotation without letting a caller drive fetches at will.
    """

    def __init__(self, *, url: str, ttl_seconds: int, timeout_seconds: float = 5.0) -> None:
        self._url = url
        self._ttl = ttl_seconds
        self._timeout = timeout_seconds
        self._lock = threading.Lock()
        self._keys: PyJWKSet | None = None
        self._fetched_at = 0.0
        self._last_forced = 0.0

    def get(self, *, kid: str | None, force: bool = False) -> Any:
        with self._lock:
            fresh = self._keys is not None and (time.monotonic() - self._fetched_at) < self._ttl
            if not fresh or force:
                # Rate-limit forced refreshes so a stream of tokens with bogus
                # kids cannot turn into a stream of outbound requests.
                if force and (time.monotonic() - self._last_forced) < 10.0 and fresh:
                    pass
                else:
                    self._fetch_locked()
                    if force:
                        self._last_forced = time.monotonic()

            keys = self._keys
            if keys is None:
                raise AuthenticationError(ErrorCode.TOKEN_INVALID, "signing keys are unavailable")
            if kid is None:
                raise AuthenticationError(
                    ErrorCode.TOKEN_INVALID,
                    "token header has no kid; cannot select a signing key",
                )
            for key in keys.keys:
                if key.key_id == kid:
                    return key.key
        raise AuthenticationError(
            ErrorCode.TOKEN_INVALID,
            "token was signed with a key this gateway does not trust",
        )

    def _fetch_locked(self) -> None:
        try:
            response = httpx.get(self._url, timeout=self._timeout)
            response.raise_for_status()
            self._keys = PyJWKSet.from_dict(response.json())
            self._fetched_at = time.monotonic()
        except Exception as exc:
            if self._keys is None:
                raise AuthenticationError(
                    ErrorCode.DEPENDENCY_UNAVAILABLE,
                    "cannot reach the configured JWKS endpoint",
                ) from exc
            # Keep serving with the cached set rather than failing open or shut
            # on a transient identity-provider blip.


class TokenVerifier:
    """Verifies bearer tokens against one configured issuer."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._jwks: _JwksCache | None = None
        if settings.oidc_jwks_url:
            self._jwks = _JwksCache(
                url=settings.oidc_jwks_url, ttl_seconds=settings.oidc_jwks_cache_seconds
            )

    @property
    def configured(self) -> bool:
        return bool(self._settings.oidc_issuer and self._jwks)

    def verify(self, token: str) -> Principal:
        settings = self._settings
        if not self.configured:
            raise AuthenticationError(
                ErrorCode.DEPENDENCY_UNAVAILABLE,
                "no identity provider is configured on this gateway",
            )
        assert self._jwks is not None  # noqa: S101 - implied by configured

        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AuthenticationError(ErrorCode.TOKEN_INVALID, "malformed token") from exc

        algorithm = str(header.get("alg", "")).upper()
        if algorithm not in settings.oidc_algorithms:
            # Checked before any signature work, so an unapproved algorithm is
            # never handed to a verifier that might accept it.
            raise AuthenticationError(
                ErrorCode.TOKEN_INVALID,
                f"token algorithm {algorithm or 'absent'} is not approved for this gateway",
            )

        kid = header.get("kid")
        key = self._jwks.get(kid=kid)
        try:
            claims = self._decode(token, key, algorithm)
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationError(ErrorCode.TOKEN_EXPIRED, "token has expired") from exc
        except jwt.InvalidSignatureError:
            # One rotation chance: the provider may have published a new key
            # under a kid we already cached.
            key = self._jwks.get(kid=kid, force=True)
            try:
                claims = self._decode(token, key, algorithm)
            except jwt.PyJWTError as exc:
                raise AuthenticationError(
                    ErrorCode.TOKEN_INVALID, "token signature is not valid"
                ) from exc
        except jwt.PyJWTError as exc:
            raise AuthenticationError(ErrorCode.TOKEN_INVALID, f"token rejected: {exc}") from exc

        return self._principal_from(claims, auth_method="oidc")

    def _decode(self, token: str, key: Any, algorithm: str) -> dict[str, Any]:
        settings = self._settings
        options = {
            "require": ["exp", "iss", "sub"],
            "verify_signature": True,
            "verify_exp": True,
            "verify_nbf": True,
            "verify_iat": True,
            "verify_aud": settings.oidc_audience is not None,
            "verify_iss": True,
        }
        decoded: dict[str, Any] = jwt.decode(
            token,
            key=key,
            algorithms=[algorithm],
            audience=settings.oidc_audience,
            issuer=settings.oidc_issuer,
            leeway=settings.oidc_leeway_seconds,
            options=options,  # type: ignore[arg-type]  # PyJWT types this as a TypedDict
        )
        return decoded

    def _principal_from(self, claims: dict[str, Any], *, auth_method: str) -> Principal:
        settings = self._settings

        token_use = claims.get("token_use") or claims.get("typ")
        if token_use is not None and str(token_use).lower() in {"id", "refresh"}:
            # An ID token is proof of authentication to a client, not an
            # authorization to call an API on the user's behalf.
            raise AuthenticationError(
                ErrorCode.TOKEN_INVALID,
                f"a {token_use} token is not usable as an access token here",
            )

        tenant = claims.get(settings.oidc_tenant_claim)
        if not tenant or not isinstance(tenant, str):
            raise AuthenticationError(
                ErrorCode.TOKEN_INVALID,
                f"token has no usable {settings.oidc_tenant_claim} claim; "
                "a caller cannot be mapped to a tenant",
            )

        subject = claims.get(settings.oidc_principal_claim)
        if not subject or not isinstance(subject, str):
            raise AuthenticationError(
                ErrorCode.TOKEN_INVALID,
                f"token has no {settings.oidc_principal_claim} claim",
            )

        scopes = _scopes_from(claims)
        missing = [s for s in settings.oidc_required_scopes if s not in scopes]
        if missing:
            raise AuthorizationError(
                ErrorCode.INSUFFICIENT_SCOPE,
                f"token is missing required scope(s): {', '.join(missing)}",
            )

        exp = claims.get("exp")
        expires_at = (
            _dt.datetime.fromtimestamp(float(exp), _dt.UTC) if exp else _dt.datetime.now(_dt.UTC)
        )

        return Principal(
            subject=subject,
            tenant=tenant,
            scopes=frozenset(scopes),
            issuer=str(claims.get("iss", "")),
            token_id=claims.get("jti"),
            expires_at=expires_at,
            auth_method=auth_method,
            assurance_level=claims.get("acr") or claims.get("aal"),
        )


def _scopes_from(claims: dict[str, Any]) -> set[str]:
    """Collect scopes from the two shapes providers actually emit."""
    out: set[str] = set()
    raw = claims.get("scope")
    if isinstance(raw, str):
        out.update(raw.split())
    scp = claims.get("scp")
    if isinstance(scp, str):
        out.update(scp.split())
    elif isinstance(scp, list):
        out.update(str(s) for s in scp)
    return out
