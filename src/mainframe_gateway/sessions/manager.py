"""Session creation, action execution and closure.

The creation sequence is in the order the specification gives, and the order
is the point: nothing is allocated before it is authorized, and anything
allocated is released on any later failure. The sequence is

    authenticate -> resolve principal and tenant -> validate scopes ->
    resolve the target against destination policy -> verify hostname,
    resolved address, port and network restrictions -> reserve quota ->
    allocate an opaque session id -> create the ownership record ->
    spawn a supervised worker -> connect -> negotiate -> bounded readiness
    wait -> capture the initial screen if permitted -> commit -> return

Authentication and scope validation happen in the API dependency before this
module is entered; everything from destination policy onward is here, in
:meth:`SessionManager.create`, with a single cleanup path.

Idempotent creation is keyed on ``clientSessionId`` scoped to the tenant. The
client's correlation id is never the session id: the session id is generated
here and is the only id the gateway will act on.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

from mainframe_gateway.actions.engine import ActionType
from mainframe_gateway.audit.sink import AuditEvent, AuditRecord, AuditSink
from mainframe_gateway.auth.host_auth import HostAuthProvider
from mainframe_gateway.auth.identity import Principal
from mainframe_gateway.config.settings import Settings
from mainframe_gateway.models.actions import (
    ActionData,
    ActionRequest,
    ActionResponse,
    ActionState,
    ExecutionResult,
    Outcome,
)
from mainframe_gateway.models.errors import (
    AuthorizationError,
    ConflictError,
    ErrorCode,
    GatewayError,
    NotFoundError,
    TerminalError,
    ValidationError,
)
from mainframe_gateway.models.screens import ScreenSnapshot, TerminalProperties
from mainframe_gateway.models.sessions import (
    EXECUTABLE_STATES,
    AuthenticationStatus,
    CreateSessionRequest,
    SessionResource,
    SessionState,
    TlsMode,
)
from mainframe_gateway.observability import metrics
from mainframe_gateway.policy.actions import (
    SCOPE_RAW_TARGET,
    SCOPE_SCREEN_READ,
    ActionAuthorizer,
)
from mainframe_gateway.policy.network import NetworkGuard
from mainframe_gateway.policy.targets import TargetPolicy, TargetResolver
from mainframe_gateway.sessions.registry import (
    SessionRecord,
    SessionRegistry,
    new_session_id,
)
from mainframe_gateway.terminal.adapters.tnz_adapter import (
    DEVICE_GEOMETRY,
    TnzTerminalAdapter,
)
from mainframe_gateway.workers.protocol import Operation, Response
from mainframe_gateway.workers.supervisor import WorkerSupervisor, WorkerTerminated

LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class _IdempotentResult:
    """A remembered action response, for request deduplication.

    Gateway deduplication is not exactly-once mainframe execution, and this
    type is where that distinction is enforced rather than merely documented:
    a replay returns the response that was recorded, and a request whose
    original outcome was unknown is refused rather than replayed.
    """

    action_id: str
    response: ActionResponse
    recorded_at: float


class SessionManager:
    """Owns the session lifecycle for this process."""

    def __init__(
        self,
        *,
        settings: Settings,
        registry: SessionRegistry,
        supervisor: WorkerSupervisor,
        targets: TargetResolver,
        network: NetworkGuard,
        audit: AuditSink,
        host_auth: HostAuthProvider,
    ) -> None:
        self._settings = settings
        self._registry = registry
        self._supervisor = supervisor
        self._targets = targets
        self._network = network
        self._audit = audit
        self._host_auth = host_auth
        self._authorizer = ActionAuthorizer(policy_version=targets.version)
        self._idempotent: dict[tuple[str, str], _IdempotentResult] = {}
        # Serialization, per session and per creation key.
        #
        # The worker handle already serializes its own pipe, but that is not
        # enough: the screen-version check, the idempotency-key lookup and the
        # worker call have to be one indivisible step. Two callers that both
        # read screen version 4 and then both queued on the worker's lock
        # would each submit an Enter against the screen only one of them
        # measured, and both would be told they succeeded.
        #
        # These locks are process-local, which is exactly as far as Mode A
        # goes. Mode B has to do the same work in the store -- a unique
        # constraint on (tenant, client_session_id) and a compare-and-set on
        # the screen version -- and this is noted in the mode's limitations
        # rather than pretended away.
        self._guard = threading.Lock()
        self._session_locks: dict[str, threading.Lock] = {}
        self._creation_locks: dict[tuple[str, str], threading.Lock] = {}

    def _session_lock(self, session_id: str) -> threading.Lock:
        with self._guard:
            return self._session_locks.setdefault(session_id, threading.Lock())

    def _creation_lock(self, tenant: str, client_session_id: str) -> threading.Lock:
        with self._guard:
            return self._creation_locks.setdefault((tenant, client_session_id), threading.Lock())

    # ------------------------------------------------------------------ create

    def create(self, request: CreateSessionRequest, principal: Principal) -> SessionResource:
        """Create a session, or return the one this correlation id already made.

        Held under a per-correlation-id lock when the caller supplied one, so
        that "look for an existing session, then make one" cannot run twice
        concurrently and open two host connections for one logical request.
        """
        if not request.client_session_id:
            return self._create(request, principal)

        lock = self._creation_lock(principal.tenant, request.client_session_id)
        # Bounded, and this is the whole point of the argument. The lock is
        # what stops two concurrent requests with one correlation id opening
        # two terminals for one logical request, so it has to be held across
        # "find, then make". But the work inside it can outlast the caller's
        # own connectTimeoutMs -- a host that accepts the socket, negotiates,
        # and then never assigns a terminal is the measured case -- and an
        # unbounded wait turns that into a request with no reply at all.
        # A caller can act on 409 SESSION_BUSY. It cannot act on a hang.
        budget = self._creation_lock_timeout(request)
        if not lock.acquire(timeout=budget):
            metrics.CREATION_CONTENTION.inc()
            raise GatewayError(
                ErrorCode.SESSION_BUSY,
                f"another session creation for clientSessionId "
                f"{request.client_session_id!r} is still in progress and did not "
                f"finish within {int(budget * 1000)} ms; retry, or use a new "
                f"clientSessionId if that one's session is not wanted",
                http_status=409,
            )
        try:
            return self._create(request, principal)
        finally:
            lock.release()

    def _creation_lock_timeout(self, request: CreateSessionRequest) -> float:
        """How long to wait for another creation with the same correlation id.

        The caller's own connect budget, plus the headroom the worker call
        already allows itself, plus a little for the cleanup a failed creation
        performs. Derived rather than a constant, so a caller that asked for a
        short connect is not parked for a long one.
        """
        connect_ms = min(request.options.connect_timeout_ms, self._settings.connect_timeout_ms)
        return max(connect_ms / 1000.0 + 5.0, 1.0)

    def _create(self, request: CreateSessionRequest, principal: Principal) -> SessionResource:
        started = time.monotonic()

        # Idempotent creation, before anything is allocated.
        if request.client_session_id:
            existing = self._registry.store.find_by_client_id(
                principal.tenant, request.client_session_id
            )
            if existing is not None and not existing.finished:
                return self._resource(existing, screen=None, terminal=None)

        # --- destination policy ------------------------------------------
        target = self._resolve_target(request, principal)

        # --- network restrictions ----------------------------------------
        # Resolved here, once. The literal address goes to the worker, so the
        # socket connects to exactly what policy approved.
        destination = self._network.resolve(target.host, target.port)
        if not target.permits_hostname(target.host):
            raise AuthorizationError(
                ErrorCode.TARGET_NOT_AUTHORIZED,
                f"target {target.target_id} does not permit its own hostname; the policy "
                "document is inconsistent",
            )
        if not target.permits_address(destination.address):
            # The name matched and the address did not. That is the shape of a
            # rebinding attack, and it is refused after resolution, not before.
            self._emit(
                AuditEvent.DESTINATION_DENIED,
                principal,
                outcome="denied",
                target_ref=target.target_id,
                error_code=ErrorCode.TARGET_ADDRESS_BLOCKED.value,
                detail="resolved address outside allowedNetworks",
            )
            metrics.AUTHORIZATION_DENIALS.labels(reason="address_not_allowed").inc()
            raise AuthorizationError(
                ErrorCode.TARGET_ADDRESS_BLOCKED,
                f"{target.host} resolved to {destination.address}, which is not in the "
                f"approved ranges for target {target.target_id}",
            )

        device_type = (request.terminal.device_type or self._settings.default_device_type).upper()
        if device_type not in target.device_types:
            raise AuthorizationError(
                ErrorCode.TARGET_NOT_AUTHORIZED,
                f"device type {device_type} is not approved for target {target.target_id}",
            )
        if device_type not in DEVICE_GEOMETRY:
            raise ValidationError(
                ErrorCode.GEOMETRY_UNSUPPORTED,
                f"device type {device_type} is not supported by the installed terminal adapter",
            )
        geometry = TnzTerminalAdapter.geometry_for(device_type)

        if request.options.capture_initial_screen and not principal.has_scope(SCOPE_SCREEN_READ):
            raise AuthorizationError(
                ErrorCode.INSUFFICIENT_SCOPE,
                f"capturing the initial screen requires the {SCOPE_SCREEN_READ} scope",
            )

        # --- quota, then allocate ----------------------------------------
        self._registry.reserve(
            principal.tenant,
            target_max_sessions=target.max_sessions,
            target_id=target.target_id,
        )

        now = _dt.datetime.now(_dt.UTC)
        idle = min(
            request.options.idle_timeout_seconds,
            self._settings.session_idle_timeout_seconds,
        )
        session_id = new_session_id()
        record = SessionRecord(
            session_id=session_id,
            client_session_id=request.client_session_id,
            tenant=principal.tenant,
            principal=principal.subject,
            target_id=target.target_id,
            environment=target.environment.value,
            policy_version=self._targets.version,
            permitted_actions=tuple(sorted(target.allowed_actions)),
            state=SessionState.CREATED,
            created_at=now,
            expires_at=now
            + _dt.timedelta(seconds=self._settings.session_absolute_lifetime_seconds),
            idle_timeout_seconds=idle,
            last_activity_at=now,
        )
        self._registry.store.create(record)

        worker_started = False
        try:
            self._registry.transition(session_id, SessionState.CONNECTING)

            spawn_started = time.monotonic()
            handle = self._supervisor.spawn(session_id)
            worker_started = True
            metrics.WORKER_START_SECONDS.observe(time.monotonic() - spawn_started)
            self._registry.grant_ownership(session_id, f"pid:{handle.pid}")

            connect_timeout = min(
                request.options.connect_timeout_ms, self._settings.connect_timeout_ms
            )
            response = handle.request(
                Operation.CONNECT,
                params={
                    "host": target.host,
                    "address": destination.address,
                    "port": target.port,
                    "tls": _tls_for_adapter(target.tls),
                    "trustStore": target.trust_store,
                    "deviceType": device_type,
                    "codePage": request.terminal.code_page or self._settings.default_code_page,
                    "geometry": {"rows": geometry.rows, "columns": geometry.columns},
                    "useTn3270e": device_type.endswith("-E"),
                    "luName": request.terminal.lu_name,
                    "readinessTimeoutMs": self._settings.readiness_timeout_ms,
                },
                timeout_ms=connect_timeout,
                include_screen=request.options.capture_initial_screen,
            )
            if not response.ok:
                raise _error_from_worker(response)

            self._registry.transition(session_id, SessionState.CONNECTED)

            properties = TerminalProperties.model_validate(response.result["properties"])
            screen_version = int(response.result.get("screenVersion", 0))
            snapshot: ScreenSnapshot | None = None
            if "screen" in response.result:
                snapshot = ScreenSnapshot.model_validate(response.result["screen"])

            readiness = response.result.get("readiness") or {}
            if readiness.get("outcome") != "satisfied":
                # Connected but the keyboard never unlocked. That is a real
                # state and not a success: the session exists, and the caller
                # is told the host never became ready.
                self._registry.transition(
                    session_id,
                    SessionState.FAILED,
                    reason=f"readiness: {readiness.get('detail') or readiness.get('outcome')}",
                )
                raise TerminalError(
                    ErrorCode.KEYLOCK_TIMEOUT,
                    "the terminal connected and negotiated, but the host never unlocked "
                    ""
                    ""
                    "the "
                    f"keyboard ({readiness.get('detail') or 'no detail'})",
                    http_status=504,
                )

            host_auth = self._host_auth.authenticate(
                principal=principal, target_id=target.target_id
            )
            record = self._registry.transition(
                session_id, SessionState.READY, screen_version=screen_version
            )
            if host_auth.authenticated:
                from dataclasses import replace as _replace

                record = self._registry.store.update(
                    _replace(
                        record,
                        host_authenticated=True,
                        host_authentication_method=host_auth.method,
                    )
                )

            metrics.SESSION_CREATE_SECONDS.observe(time.monotonic() - started)
            self._update_gauges()
            self._emit(
                AuditEvent.SESSION_CREATED,
                principal,
                outcome="created",
                session_id=session_id,
                target_ref=target.target_id,
                policy_decision="allow",
            )
            return self._resource(record, screen=snapshot, terminal=properties)

        except Exception as exc:
            # One cleanup path for every failure after allocation. A session
            # that could not be completed leaves no worker and no record in a
            # state that suggests it might still work.
            if worker_started:
                self._supervisor.release(session_id)
            current = self._registry.store.get(session_id)
            if current is not None and not current.finished:
                reason = exc.message if isinstance(exc, GatewayError) else str(exc)
                with contextlib.suppress(ConflictError):
                    self._registry.transition(session_id, SessionState.FAILED, reason=reason)
            self._emit(
                AuditEvent.SESSION_CREATED,
                principal,
                outcome="failed",
                session_id=session_id,
                target_ref=target.target_id,
                error_code=exc.code.value if isinstance(exc, GatewayError) else "INTERNAL_ERROR",
            )
            self._update_gauges()
            raise

    def _resolve_target(self, request: CreateSessionRequest, principal: Principal) -> TargetPolicy:
        if request.target_id is not None:
            return self._targets.resolve_by_id(request.target_id, principal)

        assert request.target is not None  # noqa: S101 - model guarantees one of two
        # A raw descriptor needs both the deployment switch and a dedicated
        # scope. Either alone is not enough, and neither makes the descriptor
        # self-authorizing: it still has to land on a policy entry.
        if not principal.has_scope(SCOPE_RAW_TARGET):
            raise AuthorizationError(
                ErrorCode.TARGET_NOT_AUTHORIZED,
                f"a raw target descriptor requires the {SCOPE_RAW_TARGET} scope",
            )
        return self._targets.resolve_descriptor(
            host=request.target.host,
            port=request.target.port,
            tls=request.target.tls,
            principal=principal,
            enabled=self._settings.allow_raw_target_descriptor,
        )

    # ------------------------------------------------------------------- read

    def get(self, session_id: str, principal: Principal) -> SessionResource:
        record = self._registry.require_for(
            session_id, tenant=principal.tenant, principal=principal.subject
        )
        record = self._reconcile_liveness(record)
        properties: TerminalProperties | None = None
        handle = self._supervisor.get(session_id)
        if handle is not None and handle.alive and not record.finished:
            try:
                response = handle.request(Operation.STATUS, timeout_ms=3_000)
                if response.ok and response.result.get("pendingAmbiguity"):
                    record = self._mark_reconciliation(
                        record, str(response.result["pendingAmbiguity"])
                    )
            except GatewayError:
                record = self._mark_lost(record, "worker did not answer a status request")
        return self._resource(record, screen=None, terminal=properties)

    def read_screen(
        self,
        session_id: str,
        principal: Principal,
        *,
        include_fields: bool,
        include_rendering: bool,
    ) -> ScreenSnapshot:
        principal.require_scope(SCOPE_SCREEN_READ)
        record = self._executable_record(session_id, principal)
        handle = self._supervisor.require(session_id)
        response = handle.request(
            Operation.EXECUTE,
            params={
                "action": ActionType.READ_SCREEN.value,
                "includeFields": include_fields,
                "includeRendering": include_rendering,
            },
            timeout_ms=10_000,
        )
        if not response.ok:
            raise self._worker_failure(record, response)
        screen = response.result.get("data", {}).get("screen")
        if screen is None:
            raise TerminalError(
                ErrorCode.INTERNAL_ERROR,
                "the worker returned no screen for a screen read",
            )
        self._registry.touch(
            session_id, screen_version=int(response.result.get("screenVersion", 0))
        )
        return ScreenSnapshot.model_validate(screen)

    # ---------------------------------------------------------------- actions

    def execute(
        self, session_id: str, request: ActionRequest, principal: Principal
    ) -> ActionResponse:
        """Execute one action, serially with every other action on this session.

        The lock covers the idempotency lookup, the authorization decision --
        which is where ``expectedScreenVersion`` is checked -- and the worker
        call, because a check made outside the serialization is not a check.
        """
        # Taken before the record is read: the state and screen version this
        # decision rests on must not move underneath it.
        with self._session_lock(session_id):
            return self._execute_locked(session_id, request, principal)

    def _execute_locked(
        self, session_id: str, request: ActionRequest, principal: Principal
    ) -> ActionResponse:
        record = self._executable_record(session_id, principal)
        target = self._targets.resolve_by_id(record.target_id, principal)

        if request.idempotency_key:
            cached = self._idempotent.get((record.session_id, request.idempotency_key))
            if cached is not None:
                if cached.response.state is ActionState.UNKNOWN_OUTCOME:
                    raise ConflictError(
                        ErrorCode.UNKNOWN_OUTCOME,
                        "the original request with this idempotency key had an unknown "
                        "outcome; it will not be replayed. Establish what the host did "
                        "before resubmitting.",
                    )
                replayed = cached.response.model_copy(update={"idempotent_replay": True})
                return replayed

        fingerprint = _params_fingerprint(request)
        try:
            decision = self._authorizer.authorize(
                request=request,
                principal=principal,
                target=target,
                session_id=record.session_id,
                session_state=record.state,
                current_screen_version=record.screen_version,
                params_fingerprint=fingerprint,
            )
        except GatewayError as exc:
            metrics.AUTHORIZATION_DENIALS.labels(reason=exc.code.value).inc()
            self._emit(
                AuditEvent.ACTION_DENIED,
                principal,
                outcome="denied",
                session_id=record.session_id,
                action=request.action.value,
                target_ref=record.target_id,
                error_code=exc.code.value,
                policy_decision="deny",
            )
            raise

        action_id = f"act_{uuid.uuid4().hex}"
        submitted_at = _dt.datetime.now(_dt.UTC)
        self._emit(
            AuditEvent.ACTION_AUTHORIZED,
            principal,
            outcome="authorized",
            session_id=record.session_id,
            action_id=action_id,
            action=request.action.value,
            target_ref=record.target_id,
            policy_decision="allow",
        )

        handle = self._supervisor.require(session_id)
        timeout = min(request.timeout_ms, self._settings.max_action_timeout_ms)
        started = time.monotonic()
        try:
            response = handle.request(
                Operation.EXECUTE,
                params=request.params.model_dump(by_alias=True, mode="json"),
                timeout_ms=timeout,
                include_screen=request.include_screen,
                include_rendering=request.include_rendering,
            )
        except WorkerTerminated as exc:
            # The worker died with the action in flight. If the action could
            # transmit, nobody can say whether it did.
            metrics.WORKER_CRASHES.inc()
            if decision.may_transmit:
                self._mark_reconciliation(
                    record,
                    f"worker terminated while executing {request.action.value}: {exc.message}",
                )
                metrics.UNKNOWN_OUTCOMES.inc()
                return self._ambiguous_response(
                    action_id=action_id,
                    record=record,
                    request=request,
                    submitted_at=submitted_at,
                    started=started,
                    message=(
                        f"the worker terminated while {request.action.value} was executing; "
                        "the host may have acted. This will not be retried "
                        "automatically."
                    ),
                    transmitted=True,
                )
            self._mark_lost(record, exc.message)
            raise

        result = response.result or {}
        screen_version = int(result.get("screenVersion", record.screen_version))
        outcome_name = "ok" if response.ok else (response.error_code or "error")
        metrics.ACTION_SECONDS.labels(action=request.action.value, outcome=outcome_name).observe(
            time.monotonic() - started
        )

        if result.get("pendingAmbiguity"):
            record = self._mark_reconciliation(record, str(result["pendingAmbiguity"]))
        else:
            record = self._registry.touch(session_id, screen_version=screen_version)

        screen = ScreenSnapshot.model_validate(result["screen"]) if result.get("screen") else None
        data = _action_data(result.get("data") or {})

        if response.ok:
            execution = ExecutionResult(
                outcome=Outcome.SUCCEEDED,
                transport_connected=bool(result.get("transportConnected")),
                terminal_ready=bool(result.get("terminalReady")),
                application_verified=result.get("applicationVerified"),
                transmitted=response.transmitted,
                duration_ms=int(result.get("durationMs", 0)),
            )
            state = ActionState.COMPLETED
            self._emit(
                AuditEvent.ACTION_EXECUTED,
                principal,
                outcome="succeeded",
                session_id=record.session_id,
                action_id=action_id,
                action=request.action.value,
                target_ref=record.target_id,
            )
        else:
            code = (
                ErrorCode(response.error_code) if response.error_code else ErrorCode.INTERNAL_ERROR
            )

            if code in PRE_EXECUTION_CODES:
                # Nothing ran. Report it as the request error it is, and do
                # not invent transport or readiness values for it.
                self._emit(
                    AuditEvent.ACTION_DENIED,
                    principal,
                    outcome="rejected",
                    session_id=record.session_id,
                    action_id=action_id,
                    action=request.action.value,
                    target_ref=record.target_id,
                    error_code=code.value,
                )
                raise _error_from_worker(response)

            state, outcome = _state_for(code)
            if code is ErrorCode.UNKNOWN_OUTCOME:
                metrics.UNKNOWN_OUTCOMES.inc()
                self._emit(
                    AuditEvent.ACTION_UNKNOWN_OUTCOME,
                    principal,
                    outcome="unknown",
                    session_id=record.session_id,
                    action_id=action_id,
                    action=request.action.value,
                    target_ref=record.target_id,
                    error_code=code.value,
                )
            elif code in (
                ErrorCode.KEYLOCK_TIMEOUT,
                ErrorCode.SCREEN_TIMEOUT,
                ErrorCode.ACTION_TIMEOUT,
            ):
                metrics.ACTION_TIMEOUTS.labels(kind=code.value).inc()
            elif code is ErrorCode.HOST_DISCONNECTED:
                metrics.HOST_DISCONNECTS.inc()
                record = self._mark_lost(record, response.error_message or "host disconnected")

            execution = ExecutionResult(
                outcome=outcome,
                transport_connected=bool(result.get("transportConnected")),
                terminal_ready=bool(result.get("terminalReady")),
                application_verified=result.get("applicationVerified"),
                error_code=code,
                message=response.error_message,
                transmitted=response.transmitted,
                duration_ms=int(result.get("durationMs", 0)),
            )

        action_response = ActionResponse(
            action_id=action_id,
            session_id=record.session_id,
            action=request.action,
            state=state,
            execution=execution,
            data=data,
            screen=screen,
            screen_version=screen_version,
            submitted_at=submitted_at,
            completed_at=_dt.datetime.now(_dt.UTC),
        )

        if request.idempotency_key:
            self._idempotent[(record.session_id, request.idempotency_key)] = _IdempotentResult(
                action_id=action_id,
                response=action_response,
                recorded_at=time.monotonic(),
            )
        return action_response

    # ------------------------------------------------------------------ close

    def close(self, session_id: str, principal: Principal) -> SessionResource:
        record = self._registry.require_for(
            session_id, tenant=principal.tenant, principal=principal.subject
        )
        if record.finished:
            return self._resource(record, screen=None, terminal=None)

        with contextlib.suppress(ConflictError):
            self._registry.transition(session_id, SessionState.CLOSING)
        self._supervisor.release(session_id)
        record = self._registry.transition(session_id, SessionState.CLOSED)
        self._idempotent = {
            key: value for key, value in self._idempotent.items() if key[0] != session_id
        }
        self._update_gauges()
        self._emit(
            AuditEvent.SESSION_CLOSED,
            principal,
            outcome="closed",
            session_id=session_id,
            target_ref=record.target_id,
        )
        return self._resource(record, screen=None, terminal=None)

    # ------------------------------------------------------------- maintenance

    def sweep(self) -> dict[str, int]:
        """Expire, reclaim and detect lost workers. Safe to call repeatedly."""
        expired = 0
        lost = 0
        for record in self._registry.expired():
            self._supervisor.release(record.session_id)
            try:
                self._registry.transition(
                    record.session_id,
                    SessionState.EXPIRED,
                    reason="lifetime or idle timeout",
                )
                expired += 1
            except ConflictError:
                pass

        for session_id in self._supervisor.dead_sessions():
            dead = self._registry.store.get(session_id)
            self._supervisor.release(session_id)
            if dead is not None and not dead.finished:
                self._mark_lost(dead, "worker process exited")
                metrics.WORKER_CRASHES.inc()
                lost += 1

        for record in self._registry.lease_expired():
            if self._supervisor.get(record.session_id) is None:
                self._mark_lost(record, "ownership lease expired with no owner")
                lost += 1

        self._update_gauges()
        return {"expired": expired, "lost": lost}

    # ----------------------------------------------------------------- helpers

    def _executable_record(self, session_id: str, principal: Principal) -> SessionRecord:
        record = self._registry.require_for(
            session_id, tenant=principal.tenant, principal=principal.subject
        )
        record = self._reconcile_liveness(record)
        if record.state is SessionState.LOST:
            raise ConflictError(
                ErrorCode.SESSION_LOST,
                f"session {session_id} is lost: "
                f"{record.failure_reason or 'the worker is gone'}. "
                "A terminal connection does not survive its worker; create a new "
                "session.",
            )
        if record.finished:
            raise ConflictError(
                ErrorCode.SESSION_CLOSED,
                f"session {session_id} is {record.state.value} and will not execute actions",
            )
        if record.state not in EXECUTABLE_STATES:
            raise ConflictError(
                ErrorCode.SESSION_NOT_READY,
                f"session {session_id} is {record.state.value}, not ready for actions",
            )
        return record

    def _reconcile_liveness(self, record: SessionRecord) -> SessionRecord:
        """Check the record against reality before answering about it.

        A surviving record never implies a surviving connection. If the worker
        is gone, the session is lost, and that is decided here rather than at
        the moment an action fails.
        """
        if record.finished:
            return record
        now = _dt.datetime.now(_dt.UTC)
        if now >= record.expires_at or now >= record.idle_expires_at:
            self._supervisor.release(record.session_id)
            return self._registry.transition(
                record.session_id,
                SessionState.EXPIRED,
                reason="lifetime or idle timeout",
            )
        handle = self._supervisor.get(record.session_id)
        if record.state is not SessionState.CREATED and (handle is None or not handle.alive):
            return self._mark_lost(record, "the worker that owned this session is gone")
        return record

    def _mark_lost(self, record: SessionRecord, reason: str) -> SessionRecord:
        self._supervisor.release(record.session_id)
        try:
            updated = self._registry.transition(record.session_id, SessionState.LOST, reason=reason)
        except ConflictError:
            return record
        self._audit.emit(
            AuditRecord(
                event=AuditEvent.SESSION_LOST,
                actor=record.principal,
                tenant=record.tenant,
                outcome="lost",
                session_id=record.session_id,
                target_ref=record.target_id,
                detail=reason,
            )
        )
        self._update_gauges()
        return updated

    def _mark_reconciliation(self, record: SessionRecord, reason: str) -> SessionRecord:
        try:
            return self._registry.transition(
                record.session_id, SessionState.RECONCILIATION_REQUIRED, reason=reason
            )
        except ConflictError:
            return record

    def _worker_failure(self, record: SessionRecord, response: Response) -> GatewayError:
        code = ErrorCode(response.error_code) if response.error_code else ErrorCode.INTERNAL_ERROR
        if code is ErrorCode.HOST_DISCONNECTED:
            self._mark_lost(record, response.error_message or "host disconnected")
        return _error_from_worker(response)

    def _ambiguous_response(
        self,
        *,
        action_id: str,
        record: SessionRecord,
        request: ActionRequest,
        submitted_at: _dt.datetime,
        started: float,
        message: str,
        transmitted: bool,
    ) -> ActionResponse:
        return ActionResponse(
            action_id=action_id,
            session_id=record.session_id,
            action=request.action,
            state=ActionState.UNKNOWN_OUTCOME,
            execution=ExecutionResult(
                outcome=Outcome.UNKNOWN,
                transport_connected=False,
                terminal_ready=False,
                application_verified=None,
                error_code=ErrorCode.UNKNOWN_OUTCOME,
                message=message,
                transmitted=transmitted,
                duration_ms=int((time.monotonic() - started) * 1000),
            ),
            screen_version=record.screen_version,
            submitted_at=submitted_at,
            completed_at=_dt.datetime.now(_dt.UTC),
        )

    def _resource(
        self,
        record: SessionRecord,
        *,
        screen: ScreenSnapshot | None,
        terminal: TerminalProperties | None,
    ) -> SessionResource:
        return SessionResource(
            session_id=record.session_id,
            client_session_id=record.client_session_id,
            state=record.state,
            target_id=record.target_id,
            environment=record.environment,
            authentication=AuthenticationStatus(
                gateway_authenticated=True,
                gateway_principal=record.principal,
                gateway_tenant=record.tenant,
                host_authenticated=record.host_authenticated,
                host_authentication_method=record.host_authentication_method,
            ),
            terminal=terminal,
            screen_version=record.screen_version,
            created_at=record.created_at,
            expires_at=record.expires_at,
            idle_expires_at=record.idle_expires_at,
            policy_version=record.policy_version,
            permitted_actions=list(record.permitted_actions),
            screen=screen,
            reconciliation_reason=record.reconciliation_reason,
            failure_reason=record.failure_reason,
        )

    def _update_gauges(self) -> None:
        counts = self._registry.counts_by_state()
        metrics.SESSIONS_ACTIVE.set(self._registry.store.count_active())
        for state in SessionState:
            metrics.SESSIONS_BY_STATE.labels(state=state.value).set(counts.get(state.value, 0))

    def _emit(
        self,
        event: AuditEvent,
        principal: Principal,
        *,
        outcome: str,
        session_id: str | None = None,
        action_id: str | None = None,
        action: str | None = None,
        target_ref: str | None = None,
        policy_decision: str | None = None,
        error_code: str | None = None,
        detail: str | None = None,
    ) -> None:
        self._audit.emit(
            AuditRecord(
                event=event,
                actor=principal.subject,
                tenant=principal.tenant,
                outcome=outcome,
                session_id=session_id,
                action_id=action_id,
                action=action,
                target_ref=target_ref,
                policy_version=self._targets.version,
                policy_decision=policy_decision,
                error_code=error_code,
                detail=detail,
            )
        )


def _tls_for_adapter(mode: TlsMode) -> str:
    return mode.value


def _params_fingerprint(request: ActionRequest) -> str:
    payload = json.dumps(
        request.params.model_dump(by_alias=True, mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def _action_data(raw: dict[str, Any]) -> ActionData | None:
    if not raw:
        return None
    return ActionData(
        text=raw.get("text"),
        found=raw.get("found"),
        hits=raw.get("hits"),
        fields=raw.get("fields"),
        properties=raw.get("properties"),
        predicates_satisfied=raw.get("predicatesSatisfied"),
    )


def _state_for(code: ErrorCode) -> tuple[ActionState, Outcome]:
    if code is ErrorCode.UNKNOWN_OUTCOME:
        return ActionState.UNKNOWN_OUTCOME, Outcome.UNKNOWN
    if code in (
        ErrorCode.ACTION_TIMEOUT,
        ErrorCode.KEYLOCK_TIMEOUT,
        ErrorCode.SCREEN_TIMEOUT,
        ErrorCode.CONNECT_TIMEOUT,
    ):
        return ActionState.TIMED_OUT, Outcome.TIMED_OUT
    if code in (ErrorCode.ACTION_REJECTED, ErrorCode.KEYBOARD_LOCKED):
        return ActionState.REJECTED, Outcome.REJECTED
    return ActionState.FAILED, Outcome.FAILED


#: Codes that mean the action was rejected **before** it ran: the request
#: itself was wrong. These are returned as typed HTTP errors rather than as a
#: 200 carrying an ActionResponse, for two reasons. A caller branching on
#: `execution.outcome` would have to treat "your coordinates are invalid" the
#: same as "the host timed out", which are not the same problem. And an
#: ActionResponse has to state `transportConnected` and `terminalReady`, which
#: nothing observed on this path -- stating them anyway would be the gateway
#: reporting a fact it does not have.
PRE_EXECUTION_CODES: frozenset[ErrorCode] = frozenset(
    {
        ErrorCode.INVALID_REQUEST,
        ErrorCode.INVALID_COORDINATES,
        ErrorCode.UNSUPPORTED_ACTION,
        ErrorCode.UNSUPPORTED_KEY,
        ErrorCode.PAYLOAD_TOO_LARGE,
        ErrorCode.FORBIDDEN,
        ErrorCode.FIELD_NOT_FOUND,
        ErrorCode.FIELD_PROTECTED,
        ErrorCode.ENCODING_FAILED,
        ErrorCode.TEXT_NOT_FOUND,
        ErrorCode.SCREEN_VERSION_CONFLICT,
        ErrorCode.WORKER_PROTOCOL_ERROR,
    }
)


_WORKER_ERROR_STATUS: dict[ErrorCode, int] = {
    ErrorCode.CONNECT_TIMEOUT: 504,
    ErrorCode.KEYLOCK_TIMEOUT: 504,
    ErrorCode.SCREEN_TIMEOUT: 504,
    ErrorCode.ACTION_TIMEOUT: 504,
    ErrorCode.DEVICE_TYPE_REJECTED: 502,
    ErrorCode.GEOMETRY_UNSUPPORTED: 502,
    ErrorCode.HOST_DISCONNECTED: 502,
    ErrorCode.KEYBOARD_LOCKED: 409,
    ErrorCode.UNKNOWN_OUTCOME: 409,
    ErrorCode.FIELD_NOT_FOUND: 404,
    ErrorCode.FIELD_PROTECTED: 409,
    ErrorCode.ENCODING_FAILED: 400,
    ErrorCode.INVALID_COORDINATES: 400,
    ErrorCode.INVALID_REQUEST: 400,
    ErrorCode.TEXT_NOT_FOUND: 404,
    ErrorCode.WORKER_PROTOCOL_ERROR: 502,
    ErrorCode.SCREEN_VERSION_CONFLICT: 409,
    ErrorCode.UNSUPPORTED_ACTION: 400,
    ErrorCode.UNSUPPORTED_KEY: 400,
    ErrorCode.PAYLOAD_TOO_LARGE: 413,
    ErrorCode.FORBIDDEN: 403,
}


def _error_from_worker(response: Response) -> GatewayError:
    code = ErrorCode(response.error_code) if response.error_code else ErrorCode.INTERNAL_ERROR
    message = response.error_message or "the terminal worker reported a failure"
    status = _WORKER_ERROR_STATUS.get(code, 502)
    if code is ErrorCode.SESSION_NOT_FOUND:
        return NotFoundError(code, message)
    return GatewayError(code, message, http_status=status)
