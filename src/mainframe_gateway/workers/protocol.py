"""The internal worker protocol: newline-delimited JSON, framed strictly.

NDJSON over a pipe is only safe with the framing rules spelled out, so they
are:

* One message per line, UTF-8, no embedded newlines (``json.dumps`` escapes
  them, and the encoder is configured not to emit non-ASCII raw).
* A maximum line length, enforced while reading. A worker that writes an
  unbounded line must not be able to exhaust the parent's memory, so the
  reader counts bytes and fails the frame rather than buffering forever.
* Every request carries a protocol version, a request id, the session it is
  bound to, the operation, validated parameters and a deadline. Every response
  carries the request id it answers.
* ``stdout`` is reserved for frames. Anything a worker wants to say goes to
  ``stderr`` as a structured, redacted diagnostic, so a stray ``print`` in a
  dependency cannot corrupt the stream -- and a line on ``stdout`` that does
  not parse is reported as a protocol error rather than ignored.

The session binding on every request is not redundant with the connection:
it is the fencing check. A worker that receives a request for a session it
does not own refuses it, which is what makes a stale route harmless.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import IO, Any, Final

PROTOCOL_VERSION: Final = "1"

#: Default maximum frame size. Configurable; enforced on both read and write.
MAX_FRAME_BYTES: Final = 1_048_576


class Operation(StrEnum):
    """Worker operations. Deliberately a small, closed set."""

    PING = "ping"
    CONNECT = "connect"
    EXECUTE = "execute"
    STATUS = "status"
    SHUTDOWN = "shutdown"


class FrameError(Exception):
    """A frame could not be read, written or parsed."""


class FrameTooLarge(FrameError):
    """A frame exceeded the configured maximum."""


@dataclass(slots=True)
class Request:
    request_id: str
    session_id: str
    operation: Operation
    params: dict[str, Any] = field(default_factory=dict)
    deadline_ms: int = 10_000
    include_screen: bool = False
    include_rendering: bool = False
    version: str = PROTOCOL_VERSION

    def to_json(self) -> dict[str, Any]:
        return {
            "v": self.version,
            "requestId": self.request_id,
            "sessionId": self.session_id,
            "op": self.operation.value,
            "params": self.params,
            "deadlineMs": self.deadline_ms,
            "includeScreen": self.include_screen,
            "includeRendering": self.include_rendering,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Request:
        version = str(data.get("v", ""))
        if version != PROTOCOL_VERSION:
            raise FrameError(
                f"protocol version {version!r} is not {PROTOCOL_VERSION!r}; "
                "a worker and its parent must agree before anything else"
            )
        for key in ("requestId", "sessionId", "op"):
            if not data.get(key):
                raise FrameError(f"request is missing {key}")
        try:
            operation = Operation(str(data["op"]))
        except ValueError as exc:
            raise FrameError(f"unknown operation {data['op']!r}") from exc

        params = data.get("params") or {}
        if not isinstance(params, dict):
            raise FrameError("params must be an object")

        return cls(
            request_id=str(data["requestId"]),
            session_id=str(data["sessionId"]),
            operation=operation,
            params=params,
            deadline_ms=int(data.get("deadlineMs", 10_000)),
            include_screen=bool(data.get("includeScreen", False)),
            include_rendering=bool(data.get("includeRendering", False)),
            version=version,
        )


@dataclass(slots=True)
class Response:
    request_id: str
    session_id: str
    ok: bool
    result: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    transmitted: bool = False
    version: str = PROTOCOL_VERSION

    def to_json(self) -> dict[str, Any]:
        return {
            "v": self.version,
            "requestId": self.request_id,
            "sessionId": self.session_id,
            "ok": self.ok,
            "result": self.result,
            "errorCode": self.error_code,
            "errorMessage": self.error_message,
            "transmitted": self.transmitted,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Response:
        version = str(data.get("v", ""))
        if version != PROTOCOL_VERSION:
            raise FrameError(f"protocol version {version!r} is not {PROTOCOL_VERSION!r}")
        if not data.get("requestId"):
            raise FrameError("response does not identify its request")
        return cls(
            request_id=str(data["requestId"]),
            session_id=str(data.get("sessionId", "")),
            ok=bool(data.get("ok")),
            result=data.get("result") or {},
            error_code=data.get("errorCode"),
            error_message=data.get("errorMessage"),
            transmitted=bool(data.get("transmitted", False)),
            version=version,
        )


def encode_frame(payload: dict[str, Any], *, max_bytes: int = MAX_FRAME_BYTES) -> bytes:
    """Serialize one frame, refusing to emit one that is too large.

    Checked on the way out as well as in. A worker that would write an
    oversized frame fails its own request with a protocol error, which is a
    far better outcome than a parent that reads half a message and resynchronizes
    somewhere in the middle of it.
    """
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(body) + 1 > max_bytes:
        raise FrameTooLarge(f"frame is {len(body) + 1} bytes, over the {max_bytes}-byte limit")
    return body + b"\n"


def write_frame(
    stream: IO[bytes], payload: dict[str, Any], *, max_bytes: int = MAX_FRAME_BYTES
) -> None:
    """Write one frame and flush it.

    The flush is not optional: an unflushed frame on a pipe is a request the
    other end waits for until its deadline.
    """
    stream.write(encode_frame(payload, max_bytes=max_bytes))
    stream.flush()


def read_frame(stream: IO[bytes], *, max_bytes: int = MAX_FRAME_BYTES) -> dict[str, Any] | None:
    """Read one frame, or ``None`` at end of stream.

    Reads a byte at a time up to the limit rather than calling ``readline()``,
    because ``readline()`` on a pipe with no newline in it buffers until the
    writer stops -- which, for a worker emitting an unbounded line, is never.
    """
    buffer = bytearray()
    while True:
        chunk = stream.read(1)
        if not chunk:
            if buffer:
                raise FrameError("stream ended mid-frame")
            return None
        if chunk == b"\n":
            break
        buffer += chunk
        if len(buffer) > max_bytes:
            raise FrameTooLarge(
                f"frame exceeded {max_bytes} bytes with no newline; abandoning the stream"
            )

    text = bytes(buffer).decode("utf-8", errors="replace").strip()
    if not text:
        return read_frame(stream, max_bytes=max_bytes)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        # Unexpected output on the frame channel. Reported, never skipped:
        # silently ignoring it is how a worker's stray print desynchronizes a
        # request/response pairing that then blames the wrong operation.
        raise FrameError(f"unparseable frame: {exc}") from exc
    if not isinstance(parsed, dict):
        raise FrameError("a frame must be a JSON object")
    return parsed
