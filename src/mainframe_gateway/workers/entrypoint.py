"""The worker process: one session, one terminal, one thread.

A worker is started with no secrets on its command line, reads framed
requests from stdin and writes framed responses to stdout. It owns exactly one
adapter and refuses any request not bound to its own session id -- which is
the fencing check that makes a stale route from the parent harmless rather
than cross-session.

``stdout`` is the frame channel and nothing else writes to it. Logging is
configured to stderr before anything else happens, because a library that
logs to stdout by default would otherwise corrupt the protocol on its first
warning.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import resource
import sys
from typing import Any

from pydantic import TypeAdapter

from mainframe_gateway.actions.engine import ActionEngine
from mainframe_gateway.models.actions import ActionParams
from mainframe_gateway.models.errors import ErrorCode, GatewayError
from mainframe_gateway.models.screens import Geometry
from mainframe_gateway.terminal.adapters.base import (
    ConnectionFailed,
    ConnectionLost,
    ConnectionSpec,
    DeviceTypeRejected,
    EncodingFailed,
    GeometryUnsupported,
    KeyboardLocked,
    TerminalAdapterError,
    TlsFailure,
    TlsRequirement,
)
from mainframe_gateway.terminal.adapters.tnz_adapter import TnzTerminalAdapter
from mainframe_gateway.terminal.screens.snapshot import build_snapshot
from mainframe_gateway.workers.protocol import (
    FrameError,
    FrameTooLarge,
    Operation,
    Request,
    Response,
    read_frame,
    write_frame,
)

LOG = logging.getLogger("mainframe_gateway.worker")


def _configure_logging(level: str) -> None:
    """Send every log line to stderr. stdout belongs to the protocol."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(handler)
    root.setLevel(level.upper())
    # TNZ logs the whole datastream at debug. That is screen content.
    logging.getLogger("tnz").setLevel(max(logging.INFO, root.level))


def _apply_limits(*, memory_mb: int, cpu_seconds: int, open_files: int = 64) -> None:
    """Apply per-process resource limits.

    A terminal session should never need much of anything, and a worker that
    cannot exceed its limits cannot take the host process down with it. Each
    limit is applied independently so one unsupported limit on one platform
    does not skip the others.
    """
    for name, limit in (
        ("RLIMIT_AS", memory_mb * 1024 * 1024),
        ("RLIMIT_CPU", cpu_seconds),
        ("RLIMIT_NOFILE", open_files),
        ("RLIMIT_NPROC", 0),
    ):
        constant = getattr(resource, name, None)
        if constant is None:
            continue
        try:
            _soft, hard = resource.getrlimit(constant)
            if name == "RLIMIT_NPROC":
                # A terminal worker forks nothing. Setting this to its current
                # soft value would be a no-op, so leave it where the parent
                # put it rather than guessing a number that breaks threading.
                continue
            target = limit if hard == resource.RLIM_INFINITY else min(limit, hard)
            resource.setrlimit(constant, (target, hard))
        except (ValueError, OSError) as exc:
            LOG.warning("could not apply %s: %s", name, exc)


#: The action parameter union, compiled once. ``ActionParams`` is a
#: ``X | Y | ...`` union rather than a class, which is why this is annotated
#: as TypeAdapter[Any]: the adapter returns the matching member.
_ACTION_PARAMS: TypeAdapter[Any] = TypeAdapter(ActionParams)  # type: ignore[arg-type]


class Worker:
    """Serves one session until told to stop, or until stdin closes."""

    def __init__(self, *, session_id: str, poll_interval_ms: int, max_frame_bytes: int) -> None:
        self.session_id = session_id
        self._max_frame_bytes = max_frame_bytes
        self._adapter = TnzTerminalAdapter(poll_interval_ms=poll_interval_ms)
        self._engine = ActionEngine(self._adapter, poll_interval_ms=poll_interval_ms)
        self._connected = False

    # ------------------------------------------------------------------- loop

    def serve(self, stdin: Any, stdout: Any) -> int:
        while True:
            try:
                frame = read_frame(stdin, max_bytes=self._max_frame_bytes)
            except FrameTooLarge as exc:
                # The stream cannot be resynchronized after this: there is no
                # way to know where the oversized frame ended.
                LOG.error("oversized inbound frame: %s", exc)
                return 2
            except FrameError as exc:
                LOG.error("unreadable inbound frame: %s", exc)
                return 2

            if frame is None:
                LOG.info("parent closed stdin; shutting down")
                break

            try:
                request = Request.from_json(frame)
            except FrameError as exc:
                self._write(
                    stdout,
                    Response(
                        request_id=str(frame.get("requestId", "")),
                        session_id=self.session_id,
                        ok=False,
                        error_code=ErrorCode.WORKER_PROTOCOL_ERROR.value,
                        error_message=str(exc),
                    ),
                )
                continue

            if request.session_id != self.session_id:
                # Fencing. A request for another session is refused outright,
                # never executed "because it arrived here".
                self._write(
                    stdout,
                    Response(
                        request_id=request.request_id,
                        session_id=self.session_id,
                        ok=False,
                        error_code=ErrorCode.WORKER_PROTOCOL_ERROR.value,
                        error_message=(
                            "this worker owns a different session; refusing the request"
                        ),
                    ),
                )
                continue

            response = self._handle(request)
            self._write(stdout, response)
            if request.operation is Operation.SHUTDOWN:
                break

        self._cleanup()
        return 0

    def _write(self, stdout: Any, response: Response) -> None:
        try:
            write_frame(stdout, response.to_json(), max_bytes=self._max_frame_bytes)
        except FrameTooLarge:
            # Replace the payload rather than the pairing: the parent still
            # needs an answer carrying this request id.
            write_frame(
                stdout,
                Response(
                    request_id=response.request_id,
                    session_id=self.session_id,
                    ok=False,
                    error_code=ErrorCode.PAYLOAD_TOO_LARGE.value,
                    error_message="the response exceeded the frame limit",
                    transmitted=response.transmitted,
                ).to_json(),
                max_bytes=self._max_frame_bytes,
            )
        except BrokenPipeError:
            LOG.warning("parent went away while writing a response")
            raise

    def _cleanup(self) -> None:
        """Every connection has an explicit cleanup path, and this is it."""
        try:
            self._adapter.disconnect()
        except Exception:
            LOG.exception("adapter cleanup failed")

    # ---------------------------------------------------------------- handlers

    def _handle(self, request: Request) -> Response:
        try:
            match request.operation:
                case Operation.PING:
                    return self._ok(request, {"pong": True, "pid": os.getpid()})
                case Operation.CONNECT:
                    return self._connect(request)
                case Operation.STATUS:
                    return self._status(request)
                case Operation.EXECUTE:
                    return self._execute(request)
                case Operation.SHUTDOWN:
                    self._cleanup()
                    return self._ok(request, {"stopped": True})
        except GatewayError as exc:
            return self._fail(request, exc.code, exc.message)
        except DeviceTypeRejected as exc:
            return self._fail(request, ErrorCode.DEVICE_TYPE_REJECTED, str(exc))
        except GeometryUnsupported as exc:
            return self._fail(request, ErrorCode.GEOMETRY_UNSUPPORTED, str(exc))
        except EncodingFailed as exc:
            return self._fail(request, ErrorCode.ENCODING_FAILED, str(exc))
        except KeyboardLocked as exc:
            return self._fail(request, ErrorCode.KEYBOARD_LOCKED, str(exc))
        except TlsFailure as exc:
            # TLS_HANDSHAKE_FAILED had been declared since the first commit and
            # raised by nothing. Both subclasses reach here: a handshake that
            # failed, and a handshake that completed without the verification
            # the target requires. Neither is a timeout, and a caller told
            # CONNECT_TIMEOUT retries a certificate that will never improve.
            return self._fail(request, ErrorCode.TLS_HANDSHAKE_FAILED, str(exc))
        except ConnectionFailed as exc:
            return self._fail(request, ErrorCode.CONNECT_TIMEOUT, str(exc))
        except ConnectionLost as exc:
            return self._fail(request, ErrorCode.HOST_DISCONNECTED, str(exc))
        except TerminalAdapterError as exc:
            return self._fail(request, ErrorCode.INTERNAL_ERROR, str(exc))
        except Exception as exc:
            LOG.exception("unhandled worker error")
            return self._fail(request, ErrorCode.INTERNAL_ERROR, f"{type(exc).__name__}: {exc}")
        # No fallback arm, deliberately. ``Request.from_json`` builds
        # ``operation`` through ``Operation(...)``, so a name this worker does
        # not know is rejected while the frame is parsed, not here; and the
        # match above is exhaustive over the enumeration, which the type
        # checker enforces. Adding a member without a case is a type error
        # rather than a branch that returns NOT_IMPLEMENTED at runtime.

    def _connect(self, request: Request) -> Response:
        if self._connected:
            return self._fail(
                request, ErrorCode.INVALID_REQUEST, "this worker is already connected"
            )
        params = request.params
        geometry = Geometry(
            rows=int(params["geometry"]["rows"]),
            columns=int(params["geometry"]["columns"]),
        )
        spec = ConnectionSpec(
            host=str(params["host"]),
            address=str(params["address"]),
            port=int(params["port"]),
            tls=TlsRequirement(str(params["tls"])),
            device_type=str(params["deviceType"]),
            code_page=str(params["codePage"]),
            geometry=geometry,
            use_tn3270e=bool(params.get("useTn3270e", True)),
            lu_name=params.get("luName") or None,
            trust_store=params.get("trustStore") or None,
        )
        status = self._adapter.connect(spec, timeout_ms=request.deadline_ms)
        self._connected = True

        result: dict[str, Any] = {
            "connection": {
                "state": status.state.value,
                "secure": status.secure,
                "certificateVerified": status.certificate_verified,
                "hostnameVerified": status.hostname_verified,
            },
            "properties": self._adapter.get_terminal_properties().model_dump(
                by_alias=True, mode="json"
            ),
        }

        readiness_ms = int(params.get("readinessTimeoutMs", request.deadline_ms))
        wait = self._adapter.wait_for_unlock(timeout_ms=readiness_ms)
        result["readiness"] = {
            "outcome": wait.outcome.value,
            "elapsedMs": wait.elapsed_ms,
            "detail": wait.detail,
        }

        screen = self._engine.prime()
        result["screenVersion"] = self._engine.screen_version
        if request.include_screen:
            result["screen"] = build_snapshot(
                screen,
                screen_version=self._engine.screen_version,
                include_fields=True,
                include_rendering=request.include_rendering,
            ).model_dump(by_alias=True, mode="json")
        return self._ok(request, result)

    def _status(self, request: Request) -> Response:
        status = self._adapter.get_connection_state()
        return self._ok(
            request,
            {
                "connection": status.state.value,
                "lostReason": status.lost_reason,
                "screenVersion": self._engine.screen_version,
                "pendingAmbiguity": self._engine.pending_ambiguity,
                "pid": os.getpid(),
            },
        )

    def _execute(self, request: Request) -> Response:
        # Validated here, in the worker, and not only at the API boundary. The
        # worker is the thing that touches the terminal, and it does not trust
        # its parent to have checked: a malformed params object is a protocol
        # error, not an action.
        params = _ACTION_PARAMS.validate_python(request.params)
        outcome = self._engine.execute(
            params,
            timeout_ms=request.deadline_ms,
            include_screen=request.include_screen,
            include_rendering=request.include_rendering,
        )
        payload: dict[str, Any] = {
            "transportConnected": outcome.transport_connected,
            "terminalReady": outcome.terminal_ready,
            "applicationVerified": outcome.application_verified,
            "durationMs": outcome.duration_ms,
            "screenVersion": outcome.screen_version,
            "data": outcome.data,
            "pendingAmbiguity": self._engine.pending_ambiguity,
        }
        if outcome.screen is not None:
            payload["screen"] = outcome.screen.model_dump(by_alias=True, mode="json")

        if outcome.succeeded:
            return Response(
                request_id=request.request_id,
                session_id=self.session_id,
                ok=True,
                result=payload,
                transmitted=outcome.transmitted,
            )
        return Response(
            request_id=request.request_id,
            session_id=self.session_id,
            ok=False,
            result=payload,
            error_code=outcome.code.value if outcome.code else ErrorCode.INTERNAL_ERROR.value,
            error_message=outcome.message,
            transmitted=outcome.transmitted,
        )

    def _ok(self, request: Request, result: dict[str, Any]) -> Response:
        return Response(
            request_id=request.request_id,
            session_id=self.session_id,
            ok=True,
            result=result,
        )

    def _fail(self, request: Request, code: ErrorCode, message: str) -> Response:
        return Response(
            request_id=request.request_id,
            session_id=self.session_id,
            ok=False,
            error_code=code.value,
            error_message=message,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Mainframe gateway terminal worker")
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--poll-interval-ms", type=int, default=50)
    parser.add_argument("--max-frame-bytes", type=int, default=1_048_576)
    parser.add_argument("--memory-limit-mb", type=int, default=256)
    parser.add_argument("--cpu-seconds", type=int, default=3600)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)

    _configure_logging(args.log_level)
    _apply_limits(memory_mb=args.memory_limit_mb, cpu_seconds=args.cpu_seconds)

    LOG.info(
        "worker ready %s",
        json.dumps({"sessionId": args.session_id, "pid": os.getpid()}),
    )
    worker = Worker(
        session_id=args.session_id,
        poll_interval_ms=args.poll_interval_ms,
        max_frame_bytes=args.max_frame_bytes,
    )
    try:
        return worker.serve(sys.stdin.buffer, sys.stdout.buffer)
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        worker._cleanup()
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
