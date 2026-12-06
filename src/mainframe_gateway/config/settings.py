"""Settings, validated at startup, fail-closed in production.

Mode A (``standalone``) is a single process with an in-memory registry and no
PostgreSQL, Redis, Kubernetes or external identity provider. It exists so the
lab and a developer's laptop work with one command. It is **not** a production
profile and says so in its own health output.

Mode B (``distributed``) requires the things a production deployment cannot do
without. The rule is that absence fails startup: a missing issuer must not
silently become "authentication off". Every check in
:meth:`Settings.production_problems` is a thing that, left unset, would turn
a security control into a no-op.
"""

from __future__ import annotations

import functools
from enum import StrEnum
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class DeploymentMode(StrEnum):
    STANDALONE = "standalone"
    DISTRIBUTED = "distributed"


class Environment(StrEnum):
    DEVELOPMENT = "development"
    PRODUCTION = "production"


#: The asymmetric JWA signature algorithms this gateway will accept, by exact
#: name. A prefix test is not enough: "RSA" starts with "RS" and is not an
#: algorithm, and a typo that passes a prefix check would be configured
#: silently and then fail on every token.
APPROVED_ALGORITHMS: frozenset[str] = frozenset(
    {
        "RS256",
        "RS384",
        "RS512",
        "PS256",
        "PS384",
        "PS512",
        "ES256",
        "ES256K",
        "ES384",
        "ES512",
        "EDDSA",
    }
)


class WorkerIsolation(StrEnum):
    SUBPROCESS = "subprocess"
    """One supervised OS process per session. The only implemented mode."""


class ConfigurationError(RuntimeError):
    """Startup configuration is unusable. Never downgraded to a warning."""


class Settings(BaseSettings):
    """The whole configuration surface, in one validated object."""

    model_config = SettingsConfigDict(
        env_prefix="MFG_",
        env_nested_delimiter="__",
        extra="forbid",
        frozen=True,
    )

    # --- deployment ---------------------------------------------------------
    mode: DeploymentMode = DeploymentMode.STANDALONE
    environment: Environment = Environment.DEVELOPMENT
    role: str = Field(default="api+worker", description="api, worker, or api+worker.")
    host: str = "127.0.0.1"
    port: int = Field(default=8080, ge=1, le=65_535)
    log_level: str = "INFO"

    # --- identity -----------------------------------------------------------
    oidc_issuer: str | None = Field(
        default=None, description="Exact expected `iss`. Never taken from the token."
    )
    oidc_jwks_url: str | None = Field(
        default=None,
        description="Explicitly configured JWKS endpoint. Never discovered from a token claim.",
    )
    oidc_audience: str | None = None
    oidc_algorithms: tuple[str, ...] = Field(
        default=("RS256", "RS384", "RS512", "ES256", "ES384"),
        description="Approved signature algorithms. `none` and HMAC families are refused.",
    )
    oidc_jwks_cache_seconds: int = Field(default=300, ge=10, le=86_400)
    oidc_leeway_seconds: int = Field(default=30, ge=0, le=300)
    oidc_required_scopes: tuple[str, ...] = ("mainframe:session",)
    oidc_tenant_claim: str = "tenant"
    oidc_principal_claim: str = "sub"

    #: Development-only static token verification. Refused in production.
    dev_auth_enabled: bool = False
    dev_auth_secret: str | None = Field(default=None, repr=False)
    dev_auth_issuer: str = "urn:mainframe-gateway:dev"
    dev_auth_audience: str = "mainframe-gateway"

    # --- authorization ------------------------------------------------------
    policy_file: Path | None = Field(
        default=None,
        description="Destination and action policy document. Required in production.",
    )
    allow_raw_target_descriptor: bool = Field(
        default=False,
        description="Permit caller-supplied host/port. Forced off in production unless "
        "explicitly overridden per integration.",
    )

    # --- network egress controls -------------------------------------------
    allow_private_destinations: bool = Field(
        default=False,
        description="Permit RFC1918/loopback destinations. Needed for the local lab, "
        "refused in production.",
    )
    blocked_cidrs: tuple[str, ...] = Field(
        default=(
            "169.254.0.0/16",  # link-local, including cloud metadata
            "fe80::/10",
            "100.100.100.200/32",  # Alibaba metadata
        ),
        description="Always blocked, in every mode.",
    )
    dns_resolution_timeout_ms: int = Field(default=3_000, ge=100, le=30_000)

    # --- terminal -----------------------------------------------------------
    default_device_type: str = "IBM-3278-2-E"
    default_code_page: str = Field(
        default="cp037",
        description="Pinned explicitly: the library picks a different one from the "
        "locale if left alone.",
    )
    terminal_adapter: str = "tnz"
    connect_timeout_ms: int = Field(default=15_000, ge=100, le=120_000)
    readiness_timeout_ms: int = Field(default=20_000, ge=100, le=300_000)
    max_action_timeout_ms: int = Field(default=300_000, ge=1_000)
    screen_poll_interval_ms: int = Field(default=50, ge=10, le=1_000)
    enable_mnemonic_parsing: bool = Field(
        default=False,
        description="Interpret [Enter]-style tokens in a dedicated field. Off by "
        "default, never applied to sendText.",
    )

    # --- sessions and workers ----------------------------------------------
    worker_isolation: WorkerIsolation = WorkerIsolation.SUBPROCESS
    worker_startup_timeout_ms: int = Field(default=10_000, ge=500, le=60_000)
    worker_shutdown_grace_ms: int = Field(default=3_000, ge=100, le=30_000)
    worker_max_message_bytes: int = Field(default=1_048_576, ge=4_096)
    worker_memory_limit_mb: int = Field(default=256, ge=64)
    worker_cpu_seconds: int = Field(default=3_600, ge=10)
    max_sessions_total: int = Field(default=50, ge=1)
    max_sessions_per_tenant: int = Field(default=10, ge=1)
    max_queued_actions_per_session: int = Field(default=8, ge=1, le=1_000)
    session_absolute_lifetime_seconds: int = Field(default=43_200, ge=60)
    session_idle_timeout_seconds: int = Field(default=600, ge=10)
    session_lease_seconds: int = Field(default=30, ge=5, le=600)
    heartbeat_interval_seconds: int = Field(default=10, ge=1, le=300)
    session_sweep_interval_seconds: int = Field(
        default=15,
        ge=1,
        le=300,
        description=(
            "How often the background sweep expires sessions, reclaims dead workers "
            "and releases their quota. Nothing else drives expiry: without the sweep "
            "an idle timeout fires only if some request happens to touch that session."
        ),
    )
    max_connection_attempts: int = Field(default=2, ge=1, le=10)

    # --- storage and coordination ------------------------------------------
    database_url: str | None = Field(default=None, repr=False)
    redis_url: str | None = Field(default=None, repr=False)

    # --- data protection ----------------------------------------------------
    redact_screens_in_logs: bool = True
    audit_sink: str = Field(default="stdout", description="stdout, file or none.")
    audit_file: Path | None = None
    secret_provider: str = Field(default="env", description="env, file or none.")

    # --- transport security to the host -------------------------------------
    host_tls_trust_store: Path | None = Field(
        default=None,
        description=(
            "CA bundle used to verify mainframe certificates, for targets that do not "
            "name their own. A mainframe behind an internal CA is the ordinary case, "
            "and without this the only trust anchors are the platform's."
        ),
    )

    # --- observability ------------------------------------------------------
    metrics_enabled: bool = True
    tracing_enabled: bool = False
    otlp_endpoint: str | None = None

    @field_validator("oidc_algorithms")
    @classmethod
    def _approved_algorithms(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Refuse `none` and symmetric algorithms outright.

        ``alg=none`` needs no explanation. The HMAC family is refused because
        a resource server that accepts both RS256 and HS256 can be attacked by
        re-signing a token with the public key as the HMAC secret; the fix is
        not to allow both, it is not to allow HS at all.
        """
        normalized = tuple(a.upper() for a in value)
        if not normalized:
            raise ValueError("at least one signature algorithm must be approved")
        for alg in normalized:
            if alg == "NONE":
                raise ValueError("alg=none is never acceptable")
            if alg.startswith("HS"):
                raise ValueError(
                    f"symmetric algorithm {alg} is refused: it enables key-confusion "
                    "attacks against a resource server that also accepts RS/ES"
                )
            if alg not in APPROVED_ALGORITHMS:
                raise ValueError(
                    f"unapproved signature algorithm {alg}; approved: "
                    + ", ".join(sorted(APPROVED_ALGORITHMS))
                )
        return normalized

    @field_validator("role")
    @classmethod
    def _known_role(cls, value: str) -> str:
        if value not in {"api", "worker", "api+worker"}:
            raise ValueError("role must be api, worker or api+worker")
        return value

    @field_validator("default_code_page")
    @classmethod
    def _code_page_installed(cls, value: str) -> str:
        import codecs

        try:
            codecs.lookup(value)
        except LookupError as exc:
            raise ValueError(f"code page {value!r} is not available in this Python") from exc
        return value

    @model_validator(mode="after")
    def _coherent(self) -> Settings:
        if self.mode is DeploymentMode.DISTRIBUTED and not self.database_url:
            raise ValueError(
                "distributed mode requires MFG_DATABASE_URL for durable session metadata"
            )
        if self.dev_auth_enabled and not self.dev_auth_secret:
            raise ValueError("dev_auth_enabled requires MFG_DEV_AUTH_SECRET")
        if self.audit_sink == "file" and self.audit_file is None:
            raise ValueError("audit_sink=file requires MFG_AUDIT_FILE")
        return self

    # --- derived ------------------------------------------------------------

    @property
    def is_production(self) -> bool:
        return self.environment is Environment.PRODUCTION

    @property
    def serves_api(self) -> bool:
        return self.role in {"api", "api+worker"}

    @property
    def runs_workers(self) -> bool:
        return self.role in {"worker", "api+worker"}

    def production_problems(self) -> list[str]:
        """Every reason this configuration must not serve production traffic.

        Returned as a list rather than raised one at a time, so an operator
        fixes all of them in one pass instead of discovering them serially.
        """
        problems: list[str] = []
        if not self.is_production:
            return problems

        if self.dev_auth_enabled:
            problems.append(
                "dev_auth_enabled is on: development tokens are accepted. Set "
                "MFG_DEV_AUTH_ENABLED=false."
            )
        if not self.oidc_issuer:
            problems.append("oidc_issuer is unset: no token issuer would be verified.")
        if not self.oidc_jwks_url:
            problems.append(
                "oidc_jwks_url is unset: signing keys would have to come from the token itself."
            )
        if not self.oidc_audience:
            problems.append(
                "oidc_audience is unset: a token minted for any other service would pass."
            )
        if not self.oidc_required_scopes:
            problems.append(
                "oidc_required_scopes is empty: any authenticated token would be enough."
            )
        if self.policy_file is None:
            problems.append(
                "policy_file is unset: there would be no approved destination list, and "
                ""
                ""
                ""
                "deny-by-default would have nothing to allow."
            )
        if self.allow_raw_target_descriptor:
            problems.append(
                "allow_raw_target_descriptor is on: callers could name their own host and port."
            )
        if self.allow_private_destinations:
            problems.append(
                "allow_private_destinations is on: loopback and RFC1918 destinations "
                "would be reachable."
            )
        if not self.redact_screens_in_logs:
            problems.append("redact_screens_in_logs is off: host screen contents would reach logs.")
        if self.audit_sink == "none":
            problems.append("audit_sink=none: authorization decisions would not be recorded.")
        if self.mode is DeploymentMode.STANDALONE:
            problems.append(
                "mode=standalone has a non-durable in-memory registry; use distributed "
                "in production."
            )
        if self.host_tls_trust_store is not None and not self.host_tls_trust_store.is_file():
            problems.append(
                f"host_tls_trust_store points at {self.host_tls_trust_store}, which is not "
                "a file. A trust store that cannot be read is not a weaker check; every "
                "session to a target that requires verification would be refused."
            )
        return problems

    def assert_usable(self) -> None:
        """Raise unless this configuration may be served as-is."""
        problems = self.production_problems()
        if problems:
            joined = "\n  - ".join(problems)
            raise ConfigurationError(
                "refusing to start in production with this configuration:\n  - " + joined
            )


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings, read once."""
    return Settings()


def reset_settings_cache() -> None:
    """Drop the cached settings. For tests only."""
    get_settings.cache_clear()
