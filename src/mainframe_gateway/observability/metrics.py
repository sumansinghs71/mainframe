"""Prometheus metrics.

Every label here is low-cardinality on purpose. A session id, a user id or a
transaction reference as a label turns a metrics backend into a per-session
time series database and, incidentally, publishes identifiers through an
endpoint that is usually less protected than the API. Tenancy is the one
dimension worth keeping, and it is bounded by how many tenants exist.
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

REGISTRY = CollectorRegistry(auto_describe=True)

SESSIONS_ACTIVE = Gauge(
    "mfg_sessions_active", "Sessions not in a terminal state.", registry=REGISTRY
)
SESSIONS_BY_STATE = Gauge(
    "mfg_sessions_by_state",
    "Sessions by lifecycle state.",
    ["state"],
    registry=REGISTRY,
)
SESSION_CREATE_SECONDS = Histogram(
    "mfg_session_create_seconds",
    "Session creation latency, from request to a usable session.",
    buckets=(0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 60),
    registry=REGISTRY,
)
ACTION_SECONDS = Histogram(
    "mfg_action_seconds",
    "Action latency.",
    ["action", "outcome"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30),
    registry=REGISTRY,
)
WORKER_START_SECONDS = Histogram(
    "mfg_worker_start_seconds",
    "Worker startup latency.",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10),
    registry=REGISTRY,
)
WORKER_CRASHES = Counter(
    "mfg_worker_crashes_total", "Workers that exited unexpectedly.", registry=REGISTRY
)
HOST_DISCONNECTS = Counter(
    "mfg_host_disconnects_total",
    "Terminal connections lost by the host.",
    registry=REGISTRY,
)
ACTION_TIMEOUTS = Counter(
    "mfg_action_timeouts_total",
    "Actions that hit their deadline.",
    ["kind"],
    registry=REGISTRY,
)
UNKNOWN_OUTCOMES = Counter(
    "mfg_unknown_outcomes_total",
    "Transmitted actions whose result was never observed.",
    registry=REGISTRY,
)
KEYLOCK_SECONDS = Histogram(
    "mfg_keylock_seconds",
    "How long the keyboard stayed locked after a submit.",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30),
    registry=REGISTRY,
)
QUEUE_DEPTH = Gauge(
    "mfg_action_queue_depth", "Actions queued per gateway process.", registry=REGISTRY
)
AUTHORIZATION_DENIALS = Counter(
    "mfg_authorization_denials_total",
    "Requests refused by policy.",
    ["reason"],
    registry=REGISTRY,
)
CREATION_CONTENTION = Counter(
    "mfg_session_creation_contention_total",
    "Creations refused because another with the same clientSessionId was in "
    "progress. Deliberately not counted as an authorization denial: it is "
    "contention, not policy, and burying it in a security signal is how a "
    "clients-retrying-badly problem comes to look like an attack.",
    registry=REGISTRY,
)
CLEANUP_FAILURES = Counter(
    "mfg_cleanup_failures_total",
    "Resources that could not be released.",
    registry=REGISTRY,
)
