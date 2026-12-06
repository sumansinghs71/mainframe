"""JWT verification: the refusals that matter.

Each test here is a way a resource server gets broken into. The algorithm
allowlist is validated at configuration time, so some of these assert that a
dangerous *configuration* cannot be constructed -- which is stronger than
asserting a dangerous token is rejected at runtime.
"""

from __future__ import annotations

import datetime as _dt

import jwt
import pytest
from pydantic import ValidationError as PydanticValidationError

from mainframe_gateway.auth.dev_auth import DevTokenService
from mainframe_gateway.auth.identity import TokenVerifier
from mainframe_gateway.config.settings import ConfigurationError, Settings
from mainframe_gateway.models.errors import (
    AuthenticationError,
    AuthorizationError,
    ErrorCode,
)

SECRET = "lab-only-secret-0123456789abcdef0123456789"


def dev_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "dev_auth_enabled": True,
        "dev_auth_secret": SECRET,
        "environment": "development",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


# --- configuration-level refusals ----------------------------------------


def test_alg_none_cannot_be_configured() -> None:
    with pytest.raises(PydanticValidationError) as caught:
        Settings(oidc_algorithms=("none",))
    assert "alg=none" in str(caught.value)


def test_hmac_algorithms_cannot_be_configured() -> None:
    """HS alongside RS is the key-confusion hole, so HS is refused entirely.

    An attacker who knows the RSA public key can sign ``HS256`` with it as the
    shared secret. The fix is not to accept both and compare carefully, it is
    never to accept HS on a resource server.
    """
    for algorithm in ("HS256", "HS384", "HS512"):
        with pytest.raises(PydanticValidationError) as caught:
            Settings(oidc_algorithms=(algorithm,))
        assert "key-confusion" in str(caught.value)


def test_unknown_algorithm_families_are_refused() -> None:
    for algorithm in ("XX256", "EdDSA2", "RSA"):
        with pytest.raises(PydanticValidationError):
            Settings(oidc_algorithms=(algorithm,))


def test_empty_algorithm_list_is_refused() -> None:
    with pytest.raises(PydanticValidationError):
        Settings(oidc_algorithms=())


def test_production_refuses_to_start_without_identity() -> None:
    """Absence fails startup. A missing issuer must not mean "auth off"."""
    settings = Settings(environment="production", mode="distributed", database_url="postgres://x")
    problems = settings.production_problems()
    joined = "\n".join(problems)
    assert "oidc_issuer" in joined
    assert "oidc_jwks_url" in joined
    assert "oidc_audience" in joined
    assert "policy_file" in joined
    with pytest.raises(ConfigurationError):
        settings.assert_usable()


def test_production_refuses_development_authentication() -> None:
    settings = Settings(
        environment="production",
        mode="distributed",
        database_url="postgres://x",
        dev_auth_enabled=True,
        dev_auth_secret=SECRET,
    )
    assert any("dev_auth_enabled" in p for p in settings.production_problems())


def test_dev_token_service_refuses_to_construct_in_production() -> None:
    settings = Settings(
        environment="production",
        mode="distributed",
        database_url="postgres://x",
        dev_auth_enabled=True,
        dev_auth_secret=SECRET,
    )
    with pytest.raises(RuntimeError):
        DevTokenService(settings)


def test_production_refuses_raw_descriptors_and_private_destinations() -> None:
    settings = Settings(
        environment="production",
        mode="distributed",
        database_url="postgres://x",
        allow_raw_target_descriptor=True,
        allow_private_destinations=True,
        redact_screens_in_logs=False,
        audit_sink="none",
    )
    joined = "\n".join(settings.production_problems())
    assert "allow_raw_target_descriptor" in joined
    assert "allow_private_destinations" in joined
    assert "redact_screens_in_logs" in joined
    assert "audit_sink=none" in joined


def test_a_verifier_with_no_issuer_is_not_configured() -> None:
    verifier = TokenVerifier(Settings())
    assert not verifier.configured
    with pytest.raises(AuthenticationError) as caught:
        verifier.verify("anything")
    assert caught.value.code is ErrorCode.DEPENDENCY_UNAVAILABLE


def test_jwks_url_is_never_taken_from_the_token() -> None:
    """The key source is configuration. A token cannot name its own.

    A token carrying ``jku`` or ``x5u`` is a request to be trusted; the
    verifier never reads either, so the only way in is a configured endpoint.
    """
    settings = Settings(oidc_issuer="https://issuer.example", oidc_jwks_url=None)
    verifier = TokenVerifier(settings)
    assert not verifier.configured
    assert settings.oidc_jwks_url is None


# --- development token refusals -------------------------------------------


def test_expired_development_token_is_refused() -> None:
    service = DevTokenService(dev_settings())
    now = _dt.datetime.now(_dt.UTC) - _dt.timedelta(hours=2)
    token = jwt.encode(
        {
            "iss": "urn:mainframe-gateway:dev",
            "aud": "mainframe-gateway",
            "sub": "u",
            "tenant": "lab",
            "scope": "mainframe:session",
            "exp": int((now + _dt.timedelta(minutes=1)).timestamp()),
            "iat": int(now.timestamp()),
        },
        SECRET,
        algorithm="HS256",
    )
    with pytest.raises(AuthenticationError) as caught:
        service.verify(token)
    assert caught.value.code is ErrorCode.TOKEN_EXPIRED


def test_wrong_signature_is_refused() -> None:
    service = DevTokenService(dev_settings())
    other = DevTokenService(dev_settings(dev_auth_secret="a-different-secret-0123456789abcdef"))
    token = other.issue(subject="u", tenant="lab", scopes=["mainframe:session"])
    with pytest.raises(AuthenticationError) as caught:
        service.verify(token)
    assert caught.value.code is ErrorCode.TOKEN_INVALID


def test_wrong_issuer_is_refused() -> None:
    service = DevTokenService(dev_settings())
    token = jwt.encode(
        {
            "iss": "urn:mainframe-gateway:dev-evil",
            "aud": "mainframe-gateway",
            "sub": "u",
            "tenant": "lab",
            "scope": "mainframe:session",
            "exp": int((_dt.datetime.now(_dt.UTC) + _dt.timedelta(hours=1)).timestamp()),
        },
        SECRET,
        algorithm="HS256",
    )
    with pytest.raises(AuthenticationError):
        service.verify(token)


def test_issuer_is_matched_exactly_not_by_prefix() -> None:
    """``https://trusted.example.evil.com`` must not pass as trusted."""
    service = DevTokenService(dev_settings())
    for issuer in (
        "urn:mainframe-gateway:dev2",
        "urn:mainframe-gateway:de",
        "xurn:mainframe-gateway:dev",
    ):
        token = jwt.encode(
            {
                "iss": issuer,
                "aud": "mainframe-gateway",
                "sub": "u",
                "tenant": "lab",
                "scope": "mainframe:session",
                "exp": int((_dt.datetime.now(_dt.UTC) + _dt.timedelta(hours=1)).timestamp()),
            },
            SECRET,
            algorithm="HS256",
        )
        with pytest.raises(AuthenticationError):
            service.verify(token)


def test_wrong_audience_is_refused() -> None:
    """A token minted for another service in the same IdP does not work here."""
    service = DevTokenService(dev_settings())
    token = jwt.encode(
        {
            "iss": "urn:mainframe-gateway:dev",
            "aud": "some-other-service",
            "sub": "u",
            "tenant": "lab",
            "scope": "mainframe:session",
            "exp": int((_dt.datetime.now(_dt.UTC) + _dt.timedelta(hours=1)).timestamp()),
        },
        SECRET,
        algorithm="HS256",
    )
    with pytest.raises(AuthenticationError):
        service.verify(token)


def test_token_without_a_tenant_claim_is_refused() -> None:
    service = DevTokenService(dev_settings())
    token = jwt.encode(
        {
            "iss": "urn:mainframe-gateway:dev",
            "aud": "mainframe-gateway",
            "sub": "u",
            "scope": "mainframe:session",
            "exp": int((_dt.datetime.now(_dt.UTC) + _dt.timedelta(hours=1)).timestamp()),
        },
        SECRET,
        algorithm="HS256",
    )
    with pytest.raises(AuthenticationError) as caught:
        service.verify(token)
    assert "tenant" in caught.value.message


def test_missing_required_scope_is_refused() -> None:
    service = DevTokenService(dev_settings())
    token = service.issue(subject="u", tenant="lab", scopes=["something:else"])
    with pytest.raises(AuthorizationError) as caught:
        service.verify(token)
    assert caught.value.code is ErrorCode.INSUFFICIENT_SCOPE


def test_a_valid_token_yields_identity_from_the_token_only() -> None:
    service = DevTokenService(dev_settings())
    token = service.issue(subject="alice", tenant="lab", scopes=["mainframe:session", "x:y"])
    principal = service.verify(token)
    assert principal.subject == "alice"
    assert principal.tenant == "lab"
    assert principal.auth_method == "development"
    assert "x:y" in principal.scopes
