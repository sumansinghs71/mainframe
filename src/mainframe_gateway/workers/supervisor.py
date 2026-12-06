"""Worker supervision: spawn, route, bound, and always clean up.

One supervised OS process per session. That is more expensive than a thread
pool and it is the right first implementation, because the TNZ object drives
its own event loop with ``run_until_complete`` and a crash in a terminal
library should cost one session rather than every session on the host.

The rules this module enforces:

* **No shell, ever.** The worker is started from an explicit executable path
  and an argument array. There is no string to interpolate into, so there is
  nothing to inject.
* **No secrets in arguments.** Process arguments are world-readable through
  ``ps``. A worker receives its session id, its limits and nothing else; the
  destination arrives later over the pipe.
* **Every request has a deadline**, and a response that does not arrive in
  time is a typed failure rather than a hang. A dedicated reader thread per
  worker is what makes that possible: a blocking ``read`` on a pipe cannot be
  given a timeout, so the read happens somewhere a timeout can be applied
  around it.
* **Serial per session.** One lock per worker. Concurrent mutations of a
  single terminal would interleave keystrokes into whatever field the other
  action had just moved the cursor to.
* **Termination is always two-stage**: ask, wait the grace period, then kill.
  A worker that ignores shutdown does not become a leak.
"""

from __future__ import annotations

import contextlib
import logging
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

from mainframe_gateway.config.settings import Settings
from mainframe_gateway.models.errors import ErrorCode, GatewayError, TerminalError
from mainframe_gateway.workers.protocol import (
    FrameError,
    Operation,
    Request,
    Response,
    read_frame,
    write_frame,
)

LOG = logging.getLogger(__name__)


class WorkerUnavailable(TerminalError):
    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.WORKER_UNAVAILABLE, message, http_status=503)


class WorkerTerminated(TerminalError):
    """The worker is gone. Anything in flight has an unknown outcome."""

    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.WORKER_TERMINATED, message, http_status=502)


@dataclass(slots=True)
class WorkerStats:
    pid: int
    started_at: float
    requests: int = 0
    last_activity: float = 0.0


class WorkerHandle:
    """One worker process, with a reader thread and a serial request lock."""

    def __init__(
        self,
        *,
        session_id: str,
        process: subprocess.Popen[bytes],
        max_frame_bytes: int,
        shutdown_grace_ms: int,
        workdir: str | None = None,
    ) -> None:
        self.session_id = session_id
        self._process = process
        #: The private working directory this worker was given, removed when
        #: the process is reaped. None only in tests that build a handle by
        #: hand.
        self._workdir = workdir
        self._max_frame_bytes = max_frame_bytes
        self._shutdown_grace = shutdown_grace_ms / 1000.0
        self._lock = threading.Lock()
        self._inbox: queue.Queue[Response | BaseException] = queue.Queue()
        self._closed = threading.Event()
        self.stats = WorkerStats(pid=process.pid, started_at=time.monotonic())
        self._reader = threading.Thread(
            target=self._read_loop, name=f"worker-reader-{session_id[:8]}", daemon=True
        )
        self._reader.start()

    # ------------------------------------------------------------------ state

    @property
    def alive(self) -> bool:
        return self._process.poll() is None

    @property
    def returncode(self) -> int | None:
        return self._process.poll()

    @property
    def pid(self) -> int:
        return self._process.pid

    # ------------------------------------------------------------------ reads

    def _read_loop(self) -> None:
        stdout = self._process.stdout
        if stdout is None:  # pragma: no cover - always a pipe
            return
        try:
            while True:
                frame = read_frame(stdout, max_bytes=self._max_frame_bytes)
                if frame is None:
                    break
                try:
                    self._inbox.put(Response.from_json(frame))
                except FrameError as exc:
                    self._inbox.put(exc)
        except FrameError as exc:
            self._inbox.put(exc)
        except (OSError, ValueError) as exc:
            self._inbox.put(exc)
        finally:
            self._closed.set()
            self._inbox.put(
                WorkerTerminated(f"worker for session {self.session_id} closed its output stream")
            )

    # --------------------------------------------------------------- requests

    def request(
        self,
        operation: Operation,
        *,
        params: dict[str, Any] | None = None,
        timeout_ms: int,
        include_screen: bool = False,
        include_rendering: bool = False,
    ) -> Response:
        """Send one request and wait for its answer, serially.

        Correlation is checked, not assumed: a response whose request id does
        not match is dropped with a warning rather than returned, because
        returning it would answer one action with another action's result.
        """
        request = Request(
            request_id=uuid.uuid4().hex,
            session_id=self.session_id,
            operation=operation,
            params=params or {},
            deadline_ms=timeout_ms,
            include_screen=include_screen,
            include_rendering=include_rendering,
        )

        if not self._lock.acquire(timeout=max(timeout_ms / 1000.0, 0.1)):
            raise GatewayError(
                ErrorCode.SESSION_BUSY,
                "another action is already running on this session; actions on one "
                "terminal are executed one at a time",
                http_status=409,
            )
        try:
            if not self.alive:
                raise WorkerTerminated(
                    f"worker for session {self.session_id} has exited "
                    f"(status {self.returncode}); the host connection is gone"
                )

            stdin = self._process.stdin
            if stdin is None:  # pragma: no cover
                raise WorkerUnavailable("worker has no input stream")
            try:
                write_frame(stdin, request.to_json(), max_bytes=self._max_frame_bytes)
            except BrokenPipeError as exc:
                raise WorkerTerminated(
                    f"worker for session {self.session_id} closed its input before the "
                    "request was written"
                ) from exc

            self.stats.requests += 1
            self.stats.last_activity = time.monotonic()

            # A little headroom over the worker's own deadline, so a worker
            # that is about to answer "timed out" gets to say so rather than
            # being declared hung by its parent.
            budget = timeout_ms / 1000.0 + 2.0
            ends_at = time.monotonic() + budget
            while True:
                remaining = ends_at - time.monotonic()
                if remaining <= 0:
                    # ACTION_TIMEOUT is in AMBIGUOUS_CODES, which is right for
                    # an action: once an AID is on the wire, "we did not see a
                    # reply" is not evidence the host did not act. A CONNECT
                    # that never answered is the opposite -- there is no
                    # terminal, so nothing was transmitted on one -- and
                    # reporting it as ambiguous sends a caller to reconcile a
                    # session that never existed.
                    connecting = request.operation is Operation.CONNECT
                    raise TerminalError(
                        ErrorCode.CONNECT_TIMEOUT if connecting else ErrorCode.ACTION_TIMEOUT,
                        f"worker did not answer within {int(budget * 1000)} ms",
                        http_status=504,
                    )
                try:
                    item = self._inbox.get(timeout=remaining)
                except queue.Empty:
                    continue
                if isinstance(item, BaseException):
                    raise item
                if item.request_id != request.request_id:
                    LOG.warning(
                        "dropping worker response for %s while awaiting %s",
                        item.request_id,
                        request.request_id,
                    )
                    continue
                return item
        finally:
            self._lock.release()

    # ------------------------------------------------------------ termination

    def terminate(self) -> None:
        """Ask, then wait, then kill. Always reaped."""
        if self._process.poll() is not None:
            self._drain()
            return
        # Best effort: a worker that is wedged, already dying or no longer
        # reading its pipe cannot answer, and the two-stage kill below is what
        # actually ends it. The reason is logged at debug rather than raised,
        # because failing to close politely must not stop the close.
        try:
            self.request(Operation.SHUTDOWN, timeout_ms=1_000)
        except Exception as exc:  # nothing here may prevent the kill below
            LOG.debug("worker %d did not acknowledge shutdown: %s", self._process.pid, exc)

        stdin = self._process.stdin
        if stdin is not None:
            with contextlib.suppress(OSError):
                stdin.close()

        try:
            self._process.wait(timeout=self._shutdown_grace)
        except subprocess.TimeoutExpired:
            LOG.warning("worker %d ignored shutdown; terminating", self._process.pid)
            self._process.terminate()
            try:
                self._process.wait(timeout=self._shutdown_grace)
            except subprocess.TimeoutExpired:
                LOG.error("worker %d ignored SIGTERM; killing", self._process.pid)
                self._process.kill()
                self._process.wait(timeout=5)
        finally:
            self._drain()

    def _drain(self) -> None:
        for stream in (self._process.stdout, self._process.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        if self._workdir is not None:
            # Created by spawn() under the system temporary directory, and
            # removed here so a crashed or forgotten worker does not leave one
            # behind for every session the process ever opened.
            shutil.rmtree(self._workdir, ignore_errors=True)
            self._workdir = None

    def read_diagnostics(self, limit: int = 4096) -> str:
        """Read what the worker said on stderr, for a failure report."""
        stderr = self._process.stderr
        if stderr is None:
            return ""
        try:
            return stderr.read(limit).decode("utf-8", errors="replace")
        except (OSError, ValueError):
            return ""


class WorkerSupervisor:
    """Starts workers and keeps the only record of who owns what."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._workers: dict[str, WorkerHandle] = {}
        self._lock = threading.Lock()

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._workers)

    def spawn(self, session_id: str) -> WorkerHandle:
        """Start a worker for ``session_id`` and wait for it to answer.

        The worker is started with an explicit interpreter path and an argument
        array. Nothing here is a shell command, and nothing sensitive is an
        argument.
        """
        settings = self._settings
        argv = [
            sys.executable,
            "-m",
            "mainframe_gateway.workers.entrypoint",
            "--session-id",
            session_id,
            "--poll-interval-ms",
            str(settings.screen_poll_interval_ms),
            "--max-frame-bytes",
            str(settings.worker_max_message_bytes),
            "--memory-limit-mb",
            str(settings.worker_memory_limit_mb),
            "--cpu-seconds",
            str(settings.worker_cpu_seconds),
            "--log-level",
            settings.log_level,
        ]

        # A deliberately minimal environment. Inheriting the API process's
        # environment would hand a worker every credential the gateway holds.
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": os.pathsep.join(p for p in sys.path if p),
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "LC_ALL": "C",
            "LANG": "C",
            # Pinned so the terminal library cannot derive geometry or a code
            # page from the environment. The adapter sets both explicitly, and
            # this is the belt to that braces.
            "SESSION_PS_SIZE": "24x80",
            # Empty, not unset. Unset makes TNZ load its bundled logging.json,
            # which installs a logging.FileHandler on "tnz.log" in the working
            # directory -- a file written by the library, outside this
            # gateway's logging configuration and outside its redaction. An
            # empty value is the library's own documented way to install no
            # handler at all; the worker's stderr handler then carries
            # everything the "tnz" logger emits.
            "TNZ_LOGGING": "",
        }

        # A private, empty working directory, not the repository root it used
        # to inherit. A worker has no business reading or writing anything in
        # the project tree, and a library that writes a relative path -- which
        # the terminal library does, given the chance -- should land somewhere
        # that is thrown away with the session. Imports are unaffected:
        # PYTHONPATH above is explicit.
        workdir = tempfile.mkdtemp(prefix="mfg-worker-")

        try:
            process = subprocess.Popen(  # noqa: S603 - explicit argv, no shell
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                cwd=workdir,
                close_fds=True,
                start_new_session=True,
            )
        except OSError as exc:
            shutil.rmtree(workdir, ignore_errors=True)
            raise WorkerUnavailable(f"cannot start a terminal worker: {exc}") from exc

        handle = WorkerHandle(
            session_id=session_id,
            process=process,
            max_frame_bytes=settings.worker_max_message_bytes,
            shutdown_grace_ms=settings.worker_shutdown_grace_ms,
            workdir=workdir,
        )

        try:
            response = handle.request(Operation.PING, timeout_ms=settings.worker_startup_timeout_ms)
        except Exception as exc:
            diagnostics = handle.read_diagnostics()
            handle.terminate()
            raise WorkerUnavailable(
                f"terminal worker did not start: {exc}"
                + (f" (worker said: {diagnostics.strip()[:500]})" if diagnostics else "")
            ) from exc

        if not response.ok:
            handle.terminate()
            raise WorkerUnavailable(
                f"terminal worker rejected its first request: {response.error_message}"
            )

        with self._lock:
            self._workers[session_id] = handle
        LOG.info("worker started pid=%d session=%s", handle.pid, session_id)
        return handle

    def get(self, session_id: str) -> WorkerHandle | None:
        with self._lock:
            return self._workers.get(session_id)

    def require(self, session_id: str) -> WorkerHandle:
        handle = self.get(session_id)
        if handle is None:
            raise WorkerTerminated(
                f"no worker owns session {session_id}; the session is lost and a new one "
                "is required. A terminal connection does not survive its worker."
            )
        if not handle.alive:
            self.release(session_id)
            raise WorkerTerminated(
                f"the worker for session {session_id} exited with status {handle.returncode}; "
                "the host connection is gone and cannot be resumed"
            )
        return handle

    def release(self, session_id: str) -> None:
        """Terminate and forget one worker. Idempotent."""
        with self._lock:
            handle = self._workers.pop(session_id, None)
        if handle is not None:
            handle.terminate()

    def dead_sessions(self) -> list[str]:
        """Sessions whose worker has exited. Used by reclamation."""
        with self._lock:
            return [sid for sid, handle in self._workers.items() if not handle.alive]

    def shutdown(self) -> None:
        """Stop every worker. Called on graceful shutdown."""
        with self._lock:
            handles = list(self._workers.items())
            self._workers.clear()
        for session_id, handle in handles:
            LOG.info("stopping worker for session %s", session_id)
            handle.terminate()
