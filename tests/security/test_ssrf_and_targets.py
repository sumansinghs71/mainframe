"""Destination authorization: SSRF, rebinding, and deny-by-default."""

from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path

import pytest

from mainframe_gateway.auth.identity import Principal
from mainframe_gateway.config.settings import Settings
from mainframe_gateway.models.errors import (
    AuthorizationError,
    ErrorCode,
    ValidationError,
)
from mainframe_gateway.models.sessions import TlsMode
from mainframe_gateway.policy.network import NetworkGuard
from mainframe_gateway.policy.targets import TargetResolver, load_policy

METADATA_ADDRESSES = [
    "169.254.169.254",  # AWS, GCP, Azure
    "169.254.170.2",  # ECS task metadata
    "100.100.100.200",  # Alibaba
    "192.0.0.192",  # Oracle
]

PRIVATE_ADDRESSES = ["10.0.0.1", "172.16.5.9", "192.168.1.1", "127.0.0.1", "0.0.0.0"]


def principal(tenant: str = "lab", subject: str = "p1", scopes: tuple[str, ...] = ()) -> Principal:
    return Principal(
        subject=subject,
        tenant=tenant,
        scopes=frozenset(scopes or ("mainframe:session",)),
        issuer="urn:test",
        token_id="t",
        expires_at=_dt.datetime.now(_dt.UTC) + _dt.timedelta(hours=1),
        auth_method="test",
    )


@pytest.mark.parametrize("address", METADATA_ADDRESSES)
def test_metadata_endpoints_are_blocked_in_every_mode(address: str) -> None:
    """Including with private destinations enabled for the lab.

    There is no setting that re-enables these. A terminal gateway has no
    reason to reach a metadata endpoint, and reaching one is the payload of
    most server-side request forgery.
    """
    for allow_private in (False, True):
        guard = NetworkGuard(Settings(allow_private_destinations=allow_private))
        with pytest.raises(AuthorizationError) as caught:
            guard.check_address(address)
        assert caught.value.code is ErrorCode.TARGET_ADDRESS_BLOCKED


@pytest.mark.parametrize("address", PRIVATE_ADDRESSES)
def test_private_ranges_are_blocked_by_default(address: str) -> None:
    guard = NetworkGuard(Settings())
    with pytest.raises(AuthorizationError):
        guard.check_address(address)


def test_the_lab_exception_is_narrow() -> None:
    """It permits loopback and RFC1918, and nothing that was always blocked."""
    guard = NetworkGuard(Settings(allow_private_destinations=True))
    guard.check_address("127.0.0.1")
    guard.check_address("10.1.2.3")
    with pytest.raises(AuthorizationError):
        guard.check_address("169.254.169.254")


def test_link_local_ipv6_is_blocked() -> None:
    guard = NetworkGuard(Settings(allow_private_destinations=True))
    with pytest.raises(AuthorizationError):
        guard.check_address("fe80::1")


def test_multicast_and_broadcast_are_blocked() -> None:
    guard = NetworkGuard(Settings(allow_private_destinations=True))
    for address in ("224.0.0.1", "255.255.255.255"):
        with pytest.raises(AuthorizationError):
            guard.check_address(address)


def test_a_non_address_is_refused() -> None:
    guard = NetworkGuard(Settings())
    for value in ("not-an-ip", "", "127.0.0.1:3270", "localhost"):
        with pytest.raises(AuthorizationError):
            guard.check_address(value)


def test_resolution_checks_every_returned_address() -> None:
    """A name resolving to both a public and a loopback address is refused.

    That shape is the rebinding attack. Accepting it because the first answer
    looked acceptable would be the hole.
    """
    import socket as socket_module

    guard = NetworkGuard(Settings())
    original = socket_module.getaddrinfo

    def fake(host: str, port: int, *args: object, **kwargs: object) -> list[object]:
        del args, kwargs
        return [
            (
                socket_module.AF_INET,
                socket_module.SOCK_STREAM,
                6,
                "",
                ("93.184.216.34", port),
            ),
            (
                socket_module.AF_INET,
                socket_module.SOCK_STREAM,
                6,
                "",
                ("127.0.0.1", port),
            ),
        ]

    socket_module.getaddrinfo = fake  # type: ignore[assignment]
    try:
        with pytest.raises(AuthorizationError) as caught:
            guard.resolve("rebind.example", 3270)
        assert caught.value.code is ErrorCode.TARGET_ADDRESS_BLOCKED
    finally:
        socket_module.getaddrinfo = original  # type: ignore[assignment]


def test_resolution_failure_is_typed() -> None:
    guard = NetworkGuard(Settings())
    with pytest.raises(AuthorizationError) as caught:
        guard.resolve("this-name-does-not-resolve.invalid", 3270)
    assert caught.value.code is ErrorCode.TARGET_RESOLUTION_FAILED


# --- destination policy ---------------------------------------------------


def lab_policy() -> TargetResolver:
    return TargetResolver(load_policy(Path("lab/fixtures/policy.lab.json")))


def test_knowing_a_hostname_authorizes_nothing() -> None:
    """A raw descriptor is refused when the deployment has it disabled.

    And even when enabled it has to match a policy entry: there is no path
    from "the caller named a host" to "the connection is allowed".
    """
    resolver = lab_policy()
    with pytest.raises(AuthorizationError) as caught:
        resolver.resolve_descriptor(
            host="127.0.0.1",
            port=3270,
            tls=TlsMode.PLAINTEXT,
            principal=principal(),
            enabled=False,
        )
    assert caught.value.code is ErrorCode.TARGET_NOT_AUTHORIZED


def test_an_unmatched_descriptor_is_refused_even_when_enabled() -> None:
    resolver = lab_policy()
    with pytest.raises(AuthorizationError):
        resolver.resolve_descriptor(
            host="mainframe.internal.example",
            port=23,
            tls=TlsMode.PLAINTEXT,
            principal=principal(),
            enabled=True,
        )


def test_a_caller_cannot_ask_for_a_weaker_transport() -> None:
    resolver = TargetResolver(load_policy(_write_policy({"tls": "required", "port": 992})))
    with pytest.raises(AuthorizationError) as caught:
        resolver.resolve_descriptor(
            host="host.example",
            port=992,
            tls=TlsMode.PLAINTEXT,
            principal=principal(),
            enabled=True,
        )
    assert caught.value.code is ErrorCode.TLS_REQUIRED


def test_unknown_target_and_forbidden_target_answer_the_same() -> None:
    """So a caller cannot enumerate which target ids exist."""
    resolver = lab_policy()
    with pytest.raises(AuthorizationError) as missing:
        resolver.resolve_by_id("does-not-exist", principal())
    with pytest.raises(AuthorizationError) as forbidden:
        resolver.resolve_by_id("lab-mvs", principal(tenant="other"))
    assert missing.value.code is forbidden.value.code is ErrorCode.TARGET_NOT_AUTHORIZED


def test_a_target_restricts_its_tenants() -> None:
    resolver = lab_policy()
    assert resolver.resolve_by_id("lab-mvs", principal(tenant="lab"))
    with pytest.raises(AuthorizationError):
        resolver.resolve_by_id("lab-mvs", principal(tenant="production"))


def test_an_omitted_restriction_is_an_error_not_a_wildcard() -> None:
    """Deny-by-default has to be enforced at load time too.

    An omitted ``allowedNetworks`` would read as "no address restrictions",
    which is how a deny-by-default design quietly inverts.
    """
    for omitted in (
        "allowedNetworks",
        "allowedHostnames",
        "tenants",
        "deviceTypes",
        "maxSessions",
    ):
        path = _write_policy(remove=omitted)
        with pytest.raises(ValidationError) as caught:
            load_policy(path)
        assert omitted in caught.value.message


def test_a_production_target_cannot_be_plaintext() -> None:
    path = _write_policy({"tls": "plaintext", "environment": "production"})
    with pytest.raises(ValidationError) as caught:
        load_policy(path)
    assert "clear text" in caught.value.message


def test_duplicate_target_ids_are_refused() -> None:
    document = _base_policy()
    document["targets"].append(dict(document["targets"][0]))
    path = Path("/tmp/mfg-dup-policy.json")  # noqa: S108 - test scratch only
    path.write_text(json.dumps(document))
    with pytest.raises(ValidationError) as caught:
        load_policy(path)
    assert "duplicate" in caught.value.message


def test_address_outside_allowed_networks_is_refused() -> None:
    """The name matched and the address did not. That is the rebinding check."""
    resolver = lab_policy()
    target = resolver.resolve_by_id("lab-mvs", principal())
    assert target.permits_address("127.0.0.1")
    assert not target.permits_address("93.184.216.34")
    assert not target.permits_address("10.0.0.1")


def _base_policy() -> dict:
    return {
        "version": "test-v1",
        "targets": [
            {
                "targetId": "t1",
                "host": "host.example",
                "port": 3270,
                "tls": "required",
                "environment": "test",
                "tenants": ["lab"],
                "principals": ["*"],
                "allowedHostnames": ["host.example"],
                "allowedNetworks": ["93.184.216.0/24"],
                "deviceTypes": ["IBM-3278-2-E"],
                "allowedActions": ["readScreen"],
                "maxSessions": 1,
            }
        ],
    }


def _write_policy(overrides: dict | None = None, remove: str | None = None) -> Path:
    document = _base_policy()
    if overrides:
        document["targets"][0].update(overrides)
    if remove:
        document["targets"][0].pop(remove, None)
    path = Path("/tmp/mfg-test-policy.json")  # noqa: S108 - test scratch only
    path.write_text(json.dumps(document))
    return path
