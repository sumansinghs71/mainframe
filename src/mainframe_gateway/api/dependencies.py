"""Request-scoped wiring: settings, components and the authenticated caller.

Everything the routers need is built once at startup and stored on the
application state, so a request handler never constructs a policy engine or a
supervisor and there is exactly one of each per process.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPBearer

from mainframe_gateway.audit.sink import AuditSink, build_sink
from mainframe_gateway.auth.dev_auth import DevTokenService
from mainframe_gateway.auth.host_auth import HostAuthProvider, UnconfiguredHostAuth
from mainframe_gateway.auth.identity import Principal, TokenVerifier
from mainframe_gateway.config.settings import Settings, get_settings
from mainframe_gateway.models.errors import AuthenticationError, ErrorCode
from mainframe_gateway.policy.network import NetworkGuard
from mainframe_gateway.policy.targets import PolicyDocument, TargetResolver, load_policy
from mainframe_gateway.sessions.manager import SessionManager
from mainframe_gateway.sessions.registry import InMemorySessionStore, SessionRegistry
from mainframe_gateway.workers.supervisor import WorkerSupervisor


@dataclass(slots=True)
class Components:
    """Everything built once per process."""

    settings: Settings
    verifier: TokenVerifier
    dev_tokens: DevTokenService
    targets: TargetResolver
    network: NetworkGuard
    supervisor: WorkerSupervisor
    registry: SessionRegistry
    manager: SessionManager
    audit: AuditSink
    host_auth: HostAuthProvider

    def shutdown(self) -> None:
        """Graceful shutdown: every worker is stopped, not abandoned."""
        self.supervisor.shutdown()


def build_components(settings: Settings | None = None) -> Components:
    settings = settings or get_settings()
    settings.assert_usable()

    if settings.policy_file is not None:
        document = load_policy(
            settings.policy_file,
            default_trust_store=(
                str(settings.host_tls_trust_store) if settings.host_tls_trust_store else None
            ),
        )
    else:
        # No policy document means no approved destinations. Deny-by-default
        # with an empty allowlist is the correct behaviour, not a reason to
        # invent a default target.
        document = PolicyDocument(version="empty", targets=())

    audit = build_sink(settings.audit_sink, settings.audit_file)
    targets = TargetResolver(document)
    network = NetworkGuard(settings)
    supervisor = WorkerSupervisor(settings)
    store = InMemorySessionStore()
    registry = SessionRegistry(
        store,
        max_total=settings.max_sessions_total,
        max_per_tenant=settings.max_sessions_per_tenant,
        lease_seconds=settings.session_lease_seconds,
    )
    host_auth = UnconfiguredHostAuth()
    manager = SessionManager(
        settings=settings,
        registry=registry,
        supervisor=supervisor,
        targets=targets,
        network=network,
        audit=audit,
        host_auth=host_auth,
    )
    return Components(
        settings=settings,
        verifier=TokenVerifier(settings),
        dev_tokens=DevTokenService(settings),
        targets=targets,
        network=network,
        supervisor=supervisor,
        registry=registry,
        manager=manager,
        audit=audit,
        host_auth=host_auth,
    )


def components(request: Request) -> Components:
    return request.app.state.components  # type: ignore[no-any-return]


ComponentsDep = Annotated[Components, Depends(components)]


#: Declared so the OpenAPI document carries a bearer security scheme rather
#: than an ``Authorization`` header parameter. Its value is deliberately
#: ignored: ``HTTPBearer`` collapses "no header" and "not the Bearer scheme"
#: into the same ``None``, and those are different things to tell a caller.
#: ``auto_error=False`` keeps the 401 shape this API uses rather than
#: FastAPI's own.
_bearer = HTTPBearer(
    auto_error=False,
    description=(
        "An OAuth 2.0 / OIDC access token. The gateway verifies it as a resource server "
        ""
        ""
        ""
        "against its configured issuer and JWKS; it never takes a key location from the "
        ""
        ""
        ""
        "token. This token authenticates the caller to the gateway and is not a "
        "mainframe "
        "credential."
    ),
)


def authenticate(
    parts: ComponentsDep,
    request: Request,
    _credentials: Annotated[object, Depends(_bearer)] = None,
) -> Principal:
    """Verify the bearer token. The only source of caller identity.

    Both verifiers are tried in a fixed order, and the development verifier is
    only reachable when it is enabled -- which production configuration
    refuses. There is no header, query parameter or body field by which a
    caller can assert who it is.
    """
    authorization = request.headers.get("Authorization")
    if not authorization:
        raise AuthenticationError(
            ErrorCode.UNAUTHENTICATED, "an Authorization: Bearer token is required"
        )
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthenticationError(
            ErrorCode.UNAUTHENTICATED,
            "only the Bearer authorization scheme is accepted",
        )
    token = token.strip()

    if parts.verifier.configured:
        return parts.verifier.verify(token)
    if parts.dev_tokens.enabled:
        return parts.dev_tokens.verify(token)
    raise AuthenticationError(
        ErrorCode.DEPENDENCY_UNAVAILABLE,
        "this gateway has no identity provider configured and development "
        "authentication is off; no token can be verified",
    )


PrincipalDep = Annotated[Principal, Depends(authenticate)]
