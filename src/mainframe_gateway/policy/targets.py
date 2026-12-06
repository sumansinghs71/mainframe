"""Destination policy: deny by default, over an explicit document.

A target entry is the whole authorization for reaching a mainframe: which
tenants and principals may use it, the hostname and address ranges it is
allowed to resolve to, the port, whether TLS is required, which device types
and actions are permitted, how many sessions it allows, and what environment
it is.

Knowing a hostname authorizes nothing. There is no path in this module from
"the caller named a host" to "the connection is allowed"; the raw descriptor
path still has to match a policy entry, and the entry still has to permit the
caller.
"""

from __future__ import annotations

import fnmatch
import ipaddress
import json
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from mainframe_gateway.auth.identity import Principal
from mainframe_gateway.models.errors import (
    AuthorizationError,
    ErrorCode,
    ValidationError,
)
from mainframe_gateway.models.sessions import TlsMode


class Environment(StrEnum):
    """Classification of a destination. Drives defaults, and is audited."""

    LAB = "lab"
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


@dataclass(frozen=True, slots=True)
class TargetPolicy:
    """One approved destination."""

    target_id: str
    host: str
    port: int
    tls: TlsMode
    environment: Environment
    tenants: frozenset[str]
    principals: frozenset[str]
    allowed_hostnames: tuple[str, ...]
    allowed_networks: tuple[str, ...]
    device_types: frozenset[str]
    allowed_actions: frozenset[str]
    max_sessions: int
    trust_store: str | None = None
    """A CA bundle to verify this host's certificate against.

    Per target, because two mainframes are not obliged to share a CA, with a
    gateway-wide default in settings for the ordinary case where they do.
    ``None`` means the platform trust store.
    """
    require_expected_screen_version_for: frozenset[str] = field(default_factory=frozenset)
    require_approval_for: frozenset[str] = field(default_factory=frozenset)
    editable_fields: tuple[dict[str, Any], ...] = ()

    def permits_tenant(self, tenant: str) -> bool:
        return "*" in self.tenants or tenant in self.tenants

    def permits_principal(self, subject: str) -> bool:
        if "*" in self.principals:
            return True
        return any(fnmatch.fnmatchcase(subject, pattern) for pattern in self.principals)

    def permits_action(self, action: str) -> bool:
        return "*" in self.allowed_actions or action in self.allowed_actions

    def permits_hostname(self, hostname: str) -> bool:
        lowered = hostname.lower()
        return any(
            fnmatch.fnmatchcase(lowered, pattern.lower()) for pattern in self.allowed_hostnames
        )

    def permits_address(self, address: str) -> bool:
        """Whether a resolved address is inside this target's allowed ranges.

        This is the check that survives DNS rebinding: the name matched, and
        then the address it actually resolved to has to match too.
        """
        if not self.allowed_networks:
            return False
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        for cidr in self.allowed_networks:
            network = ipaddress.ip_network(cidr)
            if ip.version == network.version and ip in network:
                return True
        return False


@dataclass(frozen=True, slots=True)
class PolicyDocument:
    version: str
    targets: tuple[TargetPolicy, ...]

    def by_id(self, target_id: str) -> TargetPolicy | None:
        for target in self.targets:
            if target.target_id == target_id:
                return target
        return None


def load_policy(path: Path, *, default_trust_store: str | None = None) -> PolicyDocument:
    """Read and validate a policy document.

    Every field is required. A policy with an omitted ``allowedNetworks`` would
    read as "no address restrictions", and a default that broad is how a
    deny-by-default design quietly becomes allow-by-default, so an omission is
    an error.
    """
    try:
        raw = json.loads(path.read_text())
    except OSError as exc:
        raise ValidationError(
            ErrorCode.INTERNAL_ERROR, f"cannot read destination policy at {path}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise ValidationError(
            ErrorCode.INTERNAL_ERROR,
            f"destination policy at {path} is not valid JSON: {exc}",
        ) from exc

    version = str(raw.get("version") or "")
    if not version:
        raise ValidationError(ErrorCode.INTERNAL_ERROR, "policy document has no version")

    entries = raw.get("targets")
    if not isinstance(entries, list) or not entries:
        raise ValidationError(ErrorCode.INTERNAL_ERROR, "policy document has no targets")

    targets: list[TargetPolicy] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        target = _target_from(entry, index, default_trust_store)
        if target.target_id in seen:
            raise ValidationError(
                ErrorCode.INTERNAL_ERROR,
                f"duplicate targetId {target.target_id!r} in policy",
            )
        seen.add(target.target_id)
        targets.append(target)

    return PolicyDocument(version=version, targets=tuple(targets))


def _target_from(entry: object, index: int, default_trust_store: str | None = None) -> TargetPolicy:
    if not isinstance(entry, dict):
        raise ValidationError(ErrorCode.INTERNAL_ERROR, f"policy target {index} is not an object")

    def need(key: str) -> Any:
        if key not in entry or entry[key] in (None, "", [], {}):
            raise ValidationError(
                ErrorCode.INTERNAL_ERROR,
                f"policy target {index} is missing {key!r}; every field is required, because "
                "an omitted restriction would read as no restriction",
            )
        return entry[key]

    tls = TlsMode(str(need("tls")))
    environment = Environment(str(need("environment")))
    if tls is TlsMode.PLAINTEXT and environment is Environment.PRODUCTION:
        raise ValidationError(
            ErrorCode.INTERNAL_ERROR,
            f"policy target {need('targetId')!r} is production and plaintext; "
            "a production terminal session is not carried in clear text",
        )

    return TargetPolicy(
        target_id=str(need("targetId")),
        host=str(need("host")),
        port=int(need("port")),
        tls=tls,
        environment=environment,
        tenants=frozenset(str(t) for t in need("tenants")),
        principals=frozenset(str(p) for p in need("principals")),
        allowed_hostnames=tuple(str(h) for h in need("allowedHostnames")),
        allowed_networks=tuple(str(n) for n in need("allowedNetworks")),
        device_types=frozenset(str(d).upper() for d in need("deviceTypes")),
        allowed_actions=frozenset(str(a) for a in need("allowedActions")),
        max_sessions=int(need("maxSessions")),
        trust_store=_trust_store(entry, index, tls, default_trust_store),
        require_expected_screen_version_for=frozenset(
            str(a) for a in entry.get("requireExpectedScreenVersionFor", [])
        ),
        require_approval_for=frozenset(str(a) for a in entry.get("requireApprovalFor", [])),
        editable_fields=tuple(entry.get("editableFields", ())),
    )


def _trust_store(
    entry: dict[str, Any], index: int, tls: TlsMode, default_trust_store: str | None
) -> str | None:
    """Resolve and validate this target's CA bundle.

    Checked at load, not at connect. A bundle that is missing or unreadable is
    a configuration error, and finding it when the first session is created --
    against a production mainframe, in whatever the caller was doing -- is too
    late. An unverifiable TLS requirement is refused rather than relaxed, so
    the alternative to failing here is failing every session.
    """
    configured = entry.get("trustStore") or default_trust_store
    if not configured:
        return None
    if tls is not TlsMode.REQUIRED:
        raise ValidationError(
            ErrorCode.INTERNAL_ERROR,
            f"policy target {index} sets a trust store but its tls is {tls.value!r}. "
            "A CA bundle only has meaning where the certificate is verified; "
            "leaving it here would read as protection that is not applied",
        )

    path = Path(configured).expanduser()
    if not path.is_file():
        raise ValidationError(
            ErrorCode.INTERNAL_ERROR,
            f"policy target {index} names a trust store at {path} that is not a file",
        )
    try:
        with path.open("rb") as handle:
            handle.read(1)
    except OSError as exc:
        raise ValidationError(
            ErrorCode.INTERNAL_ERROR,
            f"policy target {index} names a trust store at {path} that cannot be read: {exc}",
        ) from exc
    return str(path)


class TargetResolver:
    """Decides whether a principal may reach a destination."""

    def __init__(self, document: PolicyDocument) -> None:
        self._document = document

    @property
    def version(self) -> str:
        return self._document.version

    @property
    def target_count(self) -> int:
        return len(self._document.targets)

    def visible_to(self, principal: Principal) -> list[TargetPolicy]:
        return [
            t
            for t in self._document.targets
            if t.permits_tenant(principal.tenant) and t.permits_principal(principal.subject)
        ]

    def resolve_by_id(self, target_id: str, principal: Principal) -> TargetPolicy:
        target = self._document.by_id(target_id)
        if target is None:
            # Deliberately the same shape of answer as "exists but forbidden",
            # so a caller cannot enumerate which target ids exist.
            raise AuthorizationError(
                ErrorCode.TARGET_NOT_AUTHORIZED,
                f"target {target_id!r} is not available to this caller",
            )
        self._authorize(target, principal)
        return target

    def resolve_descriptor(
        self, *, host: str, port: int, tls: TlsMode, principal: Principal, enabled: bool
    ) -> TargetPolicy:
        """Match a caller-supplied descriptor against policy.

        The descriptor does not authorize anything. It has to land on a policy
        entry that permits this caller, with the same port and a TLS mode at
        least as strong as the entry requires. A caller that knows a hostname
        and nothing else gets ``TARGET_NOT_AUTHORIZED``.
        """
        if not enabled:
            raise AuthorizationError(
                ErrorCode.TARGET_NOT_AUTHORIZED,
                "raw target descriptors are disabled on this gateway; use targetId",
            )
        for target in self._document.targets:
            if target.port != port or not target.permits_hostname(host):
                continue
            if not (
                target.permits_tenant(principal.tenant)
                and target.permits_principal(principal.subject)
            ):
                continue
            if tls is TlsMode.PLAINTEXT and target.tls is not TlsMode.PLAINTEXT:
                raise AuthorizationError(
                    ErrorCode.TLS_REQUIRED,
                    f"target for {host}:{port} requires {target.tls.value}; "
                    "a caller cannot ask for a weaker transport",
                )
            return target
        raise AuthorizationError(
            ErrorCode.TARGET_NOT_AUTHORIZED,
            f"no approved destination matches {host}:{port} for this caller",
        )

    @staticmethod
    def _authorize(target: TargetPolicy, principal: Principal) -> None:
        if not target.permits_tenant(principal.tenant):
            raise AuthorizationError(
                ErrorCode.TARGET_NOT_AUTHORIZED,
                f"target {target.target_id!r} is not available to this caller",
            )
        if not target.permits_principal(principal.subject):
            raise AuthorizationError(
                ErrorCode.TARGET_NOT_AUTHORIZED,
                f"target {target.target_id!r} is not available to this caller",
            )
