"""Two things at once.

The invariant under test is narrow and absolute: mutating actions for one
session execute serially, and two sessions do not interfere. A 3270 terminal
has one cursor and one buffer, so two overlapping writes do not produce a
merged screen -- they produce a screen neither caller asked for, and neither
caller can tell.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from conftest import auth, create_session, do_action, token_for

pytestmark = pytest.mark.protocol


def parts(client: Any) -> Any:
    return client.app.state.components


def test_concurrent_typing_into_one_session_does_not_interleave(gateway) -> None:
    """Eight writers, one session, one field: the field holds one of the values.

    If the writes interleaved, the field would hold characters from several of
    them in cursor order, and every request would still have returned 200.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    values = [f"WRITER{n}" for n in range(8)]

    def write(value: str) -> int:
        response = do_action(
            gateway,
            token,
            session_id,
            {
                "action": "fillField",
                "row": 5,
                "column": 20,
                "value": value,
                "clearFirst": True,
            },
        )
        return int(response.status_code)

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(write, values))

    assert all(code in (200, 409) for code in codes), codes
    assert 200 in codes

    extracted = do_action(
        gateway,
        token,
        session_id,
        {"action": "extract", "fieldAt": {"row": 5, "column": 20}},
    ).json()["data"]["text"]
    assert extracted in values, (
        f"the field holds {extracted!r}, which is not any single writer's value: "
        "two writes interleaved"
    )


def test_the_worker_lock_is_held_for_the_whole_action_not_the_request(gateway) -> None:
    """A slow wait must not let a second action in behind it.

    waitForText against text that never appears holds the terminal for its
    whole timeout. A read issued while it runs must queue, not overtake.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    order: list[str] = []
    lock = threading.Lock()

    def slow() -> None:
        do_action(
            gateway,
            token,
            session_id,
            {"action": "waitForText", "text": "NEVER APPEARS ON ANY SCREEN"},
            timeoutMs=1_500,
        )
        with lock:
            order.append("slow")

    def quick() -> None:
        do_action(gateway, token, session_id, {"action": "readScreen"})
        with lock:
            order.append("quick")

    slow_thread = threading.Thread(target=slow)
    slow_thread.start()
    threading.Event().wait(0.3)
    quick_thread = threading.Thread(target=quick)
    quick_thread.start()
    slow_thread.join(20)
    quick_thread.join(20)

    assert order == ["slow", "quick"], (
        f"order was {order}: the second action did not wait for the first"
    )


def test_two_sessions_run_independently(gateway) -> None:
    """Separate workers, separate connections, separate screens."""
    token = token_for(gateway)
    first = create_session(gateway, token).json()["sessionId"]
    second = create_session(gateway, token).json()["sessionId"]

    do_action(gateway, token, first, {"action": "setCursor", "row": 5, "column": 20})
    do_action(gateway, token, first, {"action": "sendText", "text": "SESSION1"})
    do_action(gateway, token, second, {"action": "setCursor", "row": 5, "column": 20})
    do_action(gateway, token, second, {"action": "sendText", "text": "SESSION2"})

    def field(session_id: str) -> str:
        return str(
            do_action(
                gateway,
                token,
                session_id,
                {"action": "extract", "fieldAt": {"row": 5, "column": 20}},
            ).json()["data"]["text"]
        )

    assert field(first) == "SESSION1"
    assert field(second) == "SESSION2"


def test_sessions_created_in_parallel_all_get_distinct_ids_and_workers(gateway) -> None:
    token = token_for(gateway)

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: create_session(gateway, token), range(4)))

    created = [r for r in responses if r.status_code == 201]
    assert len(created) == 4, [r.status_code for r in responses]

    ids = {r.json()["sessionId"] for r in created}
    assert len(ids) == 4
    pids = {parts(gateway).supervisor.require(i).pid for i in ids}
    assert len(pids) == 4, "two sessions shared a worker"


def test_idempotent_creation_under_a_race_produces_one_session(gateway) -> None:
    """Two requests with the same correlation id must not open two connections."""
    token = token_for(gateway)

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(
            pool.map(
                lambda _: create_session(gateway, token, clientSessionId="race"),
                range(4),
            )
        )

    assert all(r.status_code == 201 for r in responses), [r.status_code for r in responses]
    ids = {r.json()["sessionId"] for r in responses}
    assert len(ids) == 1, f"the same correlation id produced {len(ids)} sessions"


def test_a_concurrent_submission_loses_on_the_screen_version(gateway) -> None:
    """Optimistic concurrency, applied to the one action that cannot be undone.

    Both callers measured the same screen. Exactly one Enter may go out
    against it; the other has to be told the screen moved rather than
    submitting a second transaction against a screen it has not seen.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    version = gateway.get(
        f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)
    ).json()["screenVersion"]

    def submit() -> Any:
        return do_action(
            gateway,
            token,
            session_id,
            {"action": "pressKey", "key": "Enter"},
            timeoutMs=10_000,
            expectedScreenVersion=version,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result() for f in [pool.submit(submit), pool.submit(submit)]]

    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409], [r.text for r in results]
    conflict = next(r for r in results if r.status_code == 409)
    assert conflict.json()["code"] == "SCREEN_VERSION_CONFLICT"


def test_one_session_cannot_be_acted_on_through_another_tenants_token(
    gateway_factory, protocol_server
) -> None:
    """Concurrency does not widen access.

    A session id is not a credential: holding one says nothing about being
    allowed to use it.
    """
    client = gateway_factory(protocol_server.port)
    owner = token_for(client, tenant="lab", subject="owner")
    session_id = create_session(client, owner).json()["sessionId"]

    other_principal = token_for(client, tenant="lab", subject="somebody-else")
    assert (
        do_action(client, other_principal, session_id, {"action": "readScreen"}).status_code == 404
    )

    other_tenant = token_for(client, tenant="other-tenant")
    assert do_action(client, other_tenant, session_id, {"action": "readScreen"}).status_code in (
        403,
        404,
    )
