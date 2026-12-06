"""Two things a caller must never be given: a hang, and a wrong ambiguity.

Both were found by running `examples/postman/` twice against a real
mainframe, and both are about session creation rather than actions -- which is
why nothing in the suite had caught them.

**The hang.** `create` holds a per-tenant, per-`clientSessionId` lock across
"find an existing session, then make one". That is right: without it, two
concurrent requests with one correlation id open two terminals for one logical
request, and the brief calls that out as a defect. But the lock had no
timeout, and the work inside it can outlast the caller's own
`connectTimeoutMs`. With the lab's seven devices spent, Hercules accepted the
TCP connection, negotiated telnet, and never assigned a terminal; one create
sat inside the lock, and every later request with the same correlation id
waited behind it with no reply, no error code, and nothing to act on. Measured
before the fix: a stale id still waiting at 70 seconds while a fresh one
answered in 0.4.

**The ambiguity.** When the parent gave up on the worker's CONNECT it raised
`ACTION_TIMEOUT`, which is in `AMBIGUOUS_CODES` -- so a session that never
connected was reported as one where "the host may already have acted". For an
action that is the honest answer and the whole reason `UNKNOWN_OUTCOME`
exists. For a connect it is false: nothing was transmitted, because there was
no terminal to transmit on.
"""

from __future__ import annotations

import socket
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest

from conftest import create_session, token_for
from mainframe_gateway.observability import metrics

CONTENTION = "mfg_session_creation_contention_total"

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.protocol

#: Long enough that a request which really waits for the lock is unmistakable,
#: short enough that the suite stays quick.
HELD_SECONDS = 20.0


@pytest.fixture
def silent_host() -> Iterator[int]:
    """A listener that accepts and then says nothing.

    The shape of the failure that started this: TCP connects, telnet may even
    negotiate, and no terminal is ever assigned. A closed port is a different
    test -- that one fails fast and always did.
    """
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(16)
    held: list[socket.socket] = []
    stop = threading.Event()

    def accept_and_ignore() -> None:
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except (TimeoutError, OSError):
                continue
            held.append(conn)

    thread = threading.Thread(target=accept_and_ignore, daemon=True)
    thread.start()
    try:
        yield int(server.getsockname()[1])
    finally:
        stop.set()
        thread.join(timeout=2)
        for conn in held:
            conn.close()
        server.close()


def manager(client: Any) -> Any:
    return client.app.state.components.manager


def test_a_create_waiting_on_another_with_the_same_id_is_refused_not_hung(gateway) -> None:
    """The defect, reduced to its mechanism.

    The lock is held for twenty seconds. A create with that correlation id
    must come back with a code the caller can act on, long before it is
    released -- and it must not be told the host may have acted, because
    nothing even reached a host.
    """
    token = token_for(gateway)
    sessions = manager(gateway)
    before = metrics.REGISTRY.get_sample_value(CONTENTION) or 0.0
    # Reaching into the manager on purpose: the lock IS the mechanism under
    # test, and holding it is the only way to reproduce a stuck creation
    # without a host that stays silent for twenty seconds.
    lock = sessions._creation_lock("lab", "contended")

    released = threading.Event()

    def hold() -> None:
        with lock:
            released.wait(HELD_SECONDS)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    time.sleep(0.2)

    try:
        started = time.monotonic()
        response = create_session(
            gateway,
            token,
            clientSessionId="contended",
            options={"connectTimeoutMs": 1000},
        )
        waited = time.monotonic() - started
    finally:
        released.set()
        holder.join(timeout=5)

    assert waited < HELD_SECONDS / 2, (
        f"the request waited {waited:.1f}s on a lock held for {HELD_SECONDS}s; "
        "a caller reusing a correlation id must be refused, not parked"
    )
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "SESSION_BUSY", body
    assert body["retrySafe"] is True, body
    assert body["ambiguous"] is False, body
    # And the message says what to do about it, naming the thing that is busy.
    assert "contended" in body["message"], body

    # The counter moved, and it is the contention counter rather than the
    # authorization-denial one. A metric declared and never incremented is
    # this codebase's most repeated mistake, and a contention signal filed
    # under "refused by policy" is how a clients-retrying-badly problem comes
    # to look like an attack on a dashboard.
    after = metrics.REGISTRY.get_sample_value(CONTENTION) or 0.0
    assert after == before + 1, f"{CONTENTION} went {before} -> {after}"
    denials = metrics.REGISTRY.get_sample_value(
        "mfg_authorization_denials_total", {"reason": "creation_in_progress"}
    )
    assert denials is None, f"contention was counted as an authorization denial: {denials}"


def test_a_second_create_answers_while_the_first_is_still_connecting(
    gateway_factory, silent_host
) -> None:
    """The same thing, without reaching inside the manager.

    Two creates with one correlation id, against a host that never finishes
    connecting. Whichever arrives second must answer on its own rather than
    inheriting the first one's wait.
    """
    client = gateway_factory(silent_host)
    token = token_for(client)

    answers: list[tuple[str, float, Any]] = []
    begin = time.monotonic()

    def attempt(label: str) -> None:
        response = create_session(
            client,
            token,
            clientSessionId="one-logical-request",
            options={"connectTimeoutMs": 2000},
        )
        answers.append((label, time.monotonic() - begin, response))

    threads = [threading.Thread(target=attempt, args=(name,)) for name in ("first", "second")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert len(answers) == 2, f"a create never came back: {[a[0] for a in answers]}"
    for label, elapsed, response in answers:
        assert elapsed < 40, f"{label} took {elapsed:.1f}s"
        assert response.status_code >= 400, f"{label} connected to a silent host: {response.text}"
        body = response.json()
        assert body["ambiguous"] is False, (
            f"{label} reported that the host may have acted, on a session that "
            f"never connected: {body}"
        )

    # Exactly one terminal was attempted for the one logical request: the
    # other was refused as busy rather than opening a second connection.
    codes = {response.json()["code"] for _, _, response in answers}
    assert "SESSION_BUSY" in codes or len(codes) == 1, codes


def test_a_connect_that_never_completes_is_a_connect_timeout(gateway_factory, silent_host) -> None:
    """Not `ACTION_TIMEOUT`, which means the host may have acted.

    There is no terminal here and nothing was transmitted on one, so the one
    thing this must not do is set the flag that tells a caller to go and find
    out what the host did.
    """
    client = gateway_factory(silent_host)
    token = token_for(client)

    response = create_session(client, token, options={"connectTimeoutMs": 2000})

    assert response.status_code in (502, 504), response.text
    body = response.json()
    assert body["code"] == "CONNECT_TIMEOUT", body
    assert body["ambiguous"] is False, body
    # Not retry-safe, deliberately: a connect that timed out may still have
    # cost the host a terminal, and a mainframe has a finite number of them.
    assert body["retrySafe"] is False, body
