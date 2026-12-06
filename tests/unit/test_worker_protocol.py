"""Worker framing: the failures a pipe actually produces."""

from __future__ import annotations

import io
import json

import pytest

from mainframe_gateway.workers.protocol import (
    MAX_FRAME_BYTES,
    PROTOCOL_VERSION,
    FrameError,
    FrameTooLarge,
    Operation,
    Request,
    Response,
    encode_frame,
    read_frame,
    write_frame,
)


def test_request_round_trips() -> None:
    request = Request(
        request_id="r1",
        session_id="s1",
        operation=Operation.EXECUTE,
        params={"action": "readScreen"},
        deadline_ms=5000,
    )
    stream = io.BytesIO(encode_frame(request.to_json()))
    restored = Request.from_json(read_frame(stream) or {})
    assert restored == request


def test_a_frame_never_contains_a_newline() -> None:
    """Embedded newlines would split one message into two frames."""
    request = Request(
        request_id="r1",
        session_id="s1",
        operation=Operation.EXECUTE,
        params={"action": "sendText", "text": "line one\nline two\r\nthree"},
    )
    frame = encode_frame(request.to_json())
    assert frame.count(b"\n") == 1
    assert frame.endswith(b"\n")
    restored = Request.from_json(read_frame(io.BytesIO(frame)) or {})
    assert restored.params["text"] == "line one\nline two\r\nthree"


def test_non_ascii_text_survives_as_escapes() -> None:
    request = Request(
        request_id="r1",
        session_id="s1",
        operation=Operation.EXECUTE,
        params={"action": "sendText", "text": "café £ 日本"},
    )
    frame = encode_frame(request.to_json())
    frame.decode("ascii")  # must not raise: the encoder escapes
    restored = Request.from_json(read_frame(io.BytesIO(frame)) or {})
    assert restored.params["text"] == "café £ 日本"


def test_protocol_version_mismatch_is_refused() -> None:
    payload = {"v": "99", "requestId": "r", "sessionId": "s", "op": "ping"}
    with pytest.raises(FrameError) as caught:
        Request.from_json(payload)
    assert PROTOCOL_VERSION in str(caught.value)


def test_missing_required_fields_are_refused() -> None:
    for missing in ("requestId", "sessionId", "op"):
        payload = {
            "v": PROTOCOL_VERSION,
            "requestId": "r",
            "sessionId": "s",
            "op": "ping",
        }
        del payload[missing]
        with pytest.raises(FrameError):
            Request.from_json(payload)


def test_unknown_operation_is_refused() -> None:
    with pytest.raises(FrameError):
        Request.from_json(
            {"v": PROTOCOL_VERSION, "requestId": "r", "sessionId": "s", "op": "rm -rf"}
        )


def test_a_response_must_identify_its_request() -> None:
    with pytest.raises(FrameError):
        Response.from_json({"v": PROTOCOL_VERSION, "ok": True})


def test_oversized_frame_is_refused_on_write() -> None:
    with pytest.raises(FrameTooLarge):
        encode_frame({"x": "y" * 200}, max_bytes=100)


def test_oversized_frame_is_refused_on_read_without_buffering_it_all() -> None:
    """A writer with no newline must not be able to exhaust the reader.

    ``readline()`` would buffer until the writer stopped, which for an
    unbounded line is never, so the reader counts bytes itself.
    """
    stream = io.BytesIO(b"x" * 10_000 + b"\n")
    with pytest.raises(FrameTooLarge):
        read_frame(stream, max_bytes=1_000)


def test_unparseable_output_is_reported_not_skipped() -> None:
    """A stray print on the frame channel is an error, not something to ignore.

    Skipping it would desynchronize request and response pairing, and then an
    action would be answered with another action's result.
    """
    stream = io.BytesIO(b"Traceback (most recent call last):\n")
    with pytest.raises(FrameError):
        read_frame(stream)


def test_a_frame_must_be_an_object() -> None:
    with pytest.raises(FrameError):
        read_frame(io.BytesIO(b"[1, 2, 3]\n"))


def test_truncated_stream_is_an_error_not_an_empty_message() -> None:
    with pytest.raises(FrameError):
        read_frame(io.BytesIO(b'{"v":"1"'))


def test_end_of_stream_is_none() -> None:
    assert read_frame(io.BytesIO(b"")) is None


def test_blank_lines_are_skipped() -> None:
    stream = io.BytesIO(b"\n\n" + encode_frame({"v": PROTOCOL_VERSION, "ok": True}))
    assert read_frame(stream) == {"v": PROTOCOL_VERSION, "ok": True}


def test_write_flushes() -> None:
    class CountingStream(io.BytesIO):
        flushes = 0

        def flush(self) -> None:
            type(self).flushes += 1

    stream = CountingStream()
    write_frame(stream, {"v": PROTOCOL_VERSION, "ok": True})
    assert CountingStream.flushes == 1


def test_default_limit_is_a_megabyte() -> None:
    assert MAX_FRAME_BYTES == 1_048_576
    big = {
        "v": PROTOCOL_VERSION,
        "requestId": "r",
        "sessionId": "s",
        "op": "ping",
        "params": {"text": "a" * (MAX_FRAME_BYTES * 2)},
    }
    with pytest.raises(FrameTooLarge):
        encode_frame(big)
    assert len(json.dumps(big)) > MAX_FRAME_BYTES


def test_the_terminal_library_installs_no_log_file() -> None:
    """TNZ must not write tnz.log into whatever directory a process started in.

    Its bundled logging.json installs a FileHandler on a relative path. Two
    such files were committed to this repository before the adapter pinned
    TNZ_LOGGING, which is what this test exists to stop happening again.
    """
    import logging
    import os

    from tnz.tnz import Tnz

    import mainframe_gateway.terminal.adapters.tnz_adapter  # noqa: F401

    assert os.environ.get("TNZ_LOGGING") == ""
    Tnz.logging()
    handlers = logging.getLogger("tnz").handlers
    assert [h for h in handlers if isinstance(h, logging.FileHandler)] == []
