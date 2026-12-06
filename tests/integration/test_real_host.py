"""The gateway against a real MVS 3.8J system running under Hercules.

This is the only suite in the repository that produces integration evidence.
`tests/protocol` exercises the same adapter against `lab/protocol-server`,
which is a real TN3270E server but not a host operating system; nothing there
can tell you whether VTAM answers.

What a pass here demonstrates, precisely:

* a TN3270 session negotiated with Hercules' integrated 3270 server;
* a screen written by the host, with the fields the host defined, naming the
  real device number the host assigned;
* an AID key transmitted, the keyboard locking and unlocking, and VTAM
  reacting -- including **erasing a field this gateway had typed into**, which
  only the host can do;
* search, extraction and readiness predicates against text a mainframe wrote.

What it does **not** demonstrate, and no test here pretends otherwise:

* an application logon. The suite never signs on to TSO: it takes no
  credentials, and `authentication.hostAuthenticated` stays false throughout.
  See `test_the_gateway_does_not_claim_a_host_logon`.
* TN3270E. Hercules negotiates plain TN3270; the -E path is covered only by
  `tests/protocol`.
* a non-display field on a real host. None of the screens reached here has
  one, so redaction against real host data is still covered only by the
  fixture. `docs/testing/TEST_MATRIX.md` records that gap.
* modern z/OS. MVS 3.8J is a 1981 system. A pass here says nothing about a
  current release.

**What a real host does not give you is a fixed starting screen.** Three
things measured here, each of which cost a debugging session:

1. A new connection gets Hercules' own welcome screen, or VTAM's logon panel
   once VTAM has acquired that terminal. Both were seen on this lab minutes
   apart. So no test assumes the screen it was handed; `anchor` establishes
   one with Clear, which was measured to converge from either.
2. What VTAM writes in answer to input it cannot interpret is not fixed
   either: an erased screen once, `INPUT NOT RECOGNIZED` the next, seconds
   apart on the same device. Nothing here asserts that content. A test pinned
   to it would be a test of this minute's VTAM state.
3. A device handed to an application keeps that session across disconnects,
   and no 3270 client can take it back -- Clear included. So no test here
   issues a VTAM `LOGON`, and every assertion is written to leave the terminal
   as it was found.

And one trap worth stating because it looked like a property and was not:
**the logon panel carries a clock.** VTAM redraws it with the current time, so
"the host sent the same screen again" is true only within a second, and a test
asserting the screen version does not move across two Clears passes on its own
and fails inside a suite. Nothing here asserts a real host's screen is
unchanged after the host wrote it.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from conftest import (
    BANNER,
    DEVICE_TYPE,
    DEVICES,
    LOGON_PANEL,
    PANEL_FIELD,
    anchor,
    auth,
    create_session,
    device_number,
    do_action,
    rows,
    screen_version,
    token_for,
)

pytestmark = pytest.mark.integration

#: Typed into the host's own input field and then looked for. Not a command:
#: see point 3 of the module docstring. What matters is that the host erases
#: it, not what the host makes of it.
PROBE = "SBPROBE"


def _fill_the_panel_field(gateway, token: str, session_id: str, value: str) -> Any:
    """Type into the one input field VTAM's panel defines, and check it landed."""
    filled = do_action(
        gateway,
        token,
        session_id,
        {
            "action": "fillField",
            "row": PANEL_FIELD["row"],
            "column": PANEL_FIELD["column"],
            "value": value,
        },
    )
    assert filled.status_code == 200, filled.text
    assert filled.json()["execution"]["transmitted"] is False, (
        "filling a field is not a transmission"
    )
    assert value in "\n".join(rows(gateway, token, session_id)), (
        "the value never reached the host's field"
    )
    return filled


# --------------------------------------------------------------- the transport


def test_a_session_connects_and_negotiates(gateway, host_facts) -> None:
    token = token_for(gateway)
    created = create_session(gateway, token, clientSessionId="integration-connect")
    assert created.status_code == 201, created.text
    body = created.json()

    assert body["state"] == "READY"
    assert body["sessionId"].startswith("ses_")
    assert body["targetId"] == "lab-mvs"
    assert body["policyVersion"] == "integration-v1"

    terminal = body["terminal"]
    assert terminal["requestedDeviceType"] == DEVICE_TYPE
    assert terminal["geometry"] == {"rows": 24, "columns": 80}
    assert terminal["codePage"] == "cp037"
    assert terminal["secure"] is False, "the lab is plaintext loopback by design"

    gateway.delete(f"/v1/mainframe/sessions/{body['sessionId']}", headers=auth(token))


def test_tn3270e_is_reported_as_negotiated_not_as_requested(gateway) -> None:
    """Ask for the -E variant; the host gives plain TN3270, and it says so.

    Hercules' 3270 server negotiates TERMINAL-TYPE only. The gateway connects
    anyway and reports `tn3270e: false`, which is the whole point of keeping
    `deviceType` and `requestedDeviceType` apart: asking is not getting.
    """
    token = token_for(gateway)
    created = create_session(gateway, token, terminal={"deviceType": "IBM-3278-2-E"})
    assert created.status_code == 201, created.text
    terminal = created.json()["terminal"]

    assert terminal["requestedDeviceType"] == "IBM-3278-2-E"
    assert terminal["tn3270e"] is False, (
        "this host does not speak TN3270E; reporting true would be reporting "
        "the request back to the caller as if it were the answer"
    )
    gateway.delete(f"/v1/mainframe/sessions/{created.json()['sessionId']}", headers=auth(token))


def test_the_gateway_does_not_claim_a_host_logon(gateway) -> None:
    """A connected 3270 session is not a signed-on user, and never says it is."""
    token = token_for(gateway)
    body = create_session(gateway, token).json()
    authentication = body["authentication"]

    assert authentication["gatewayAuthenticated"] is True
    assert authentication["hostAuthenticated"] is False
    assert "hostAuthenticationMethod" not in authentication

    gateway.delete(f"/v1/mainframe/sessions/{body['sessionId']}", headers=auth(token))


# ------------------------------------------------------------- the first screen


def test_the_host_writes_a_real_screen(gateway) -> None:
    """24x80, non-empty, and with the fields the host defined.

    The initial screen arrives during connection, not after it: there is
    nothing to wait for once the session is READY, which is why this reads
    rather than waits.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]

    response = gateway.get(
        f"/v1/mainframe/sessions/{session_id}/screen?includeFields=true",
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    screen = response.json()

    assert screen["geometry"] == {"rows": 24, "columns": 80}
    assert len(screen["rows"]) == 24
    assert screen["connectionState"] == "CONNECTED"
    assert screen["keyboard"] == "UNLOCKED"
    assert screen["fingerprint"]

    text = "\n".join(screen["rows"])
    assert BANNER in text, f"the host's own banner is missing; screen was:\n{text}"

    # The host defined these, not the gateway. A screen the gateway invented
    # would have none.
    assert len(screen["fields"]) > 10, screen["fields"]
    assert all(f["row"] >= 1 and f["column"] >= 1 for f in screen["fields"])


def test_the_starting_screen_is_whichever_of_two_the_host_chose(gateway) -> None:
    """The non-determinism, asserted rather than worked around quietly.

    A connection gets Hercules' welcome screen or VTAM's logon panel depending
    on whether VTAM has acquired the terminal yet, and the caller does not get
    to choose. Both carry the banner; only one has an input field. This test
    exists so that a third possibility becomes a failure here, with the screen
    in the message, instead of a puzzling failure somewhere downstream.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    screen = gateway.get(
        f"/v1/mainframe/sessions/{session_id}/screen?includeFields=true",
        headers=auth(token),
    ).json()
    text = "\n".join(screen["rows"])

    welcome = "Hercules Version" in text
    panel = LOGON_PANEL in text
    assert welcome != panel, (
        f"the starting screen is neither of the two this host writes, or both; it was:\n{text}"
    )
    assert BANNER in text, "whichever it is, the banner identifies the system"

    editable = [f for f in screen["fields"] if not f["protected"]]
    if welcome:
        assert editable == [], "Hercules' welcome screen takes no input"
    else:
        assert len(editable) == 1, editable


def test_the_host_names_the_device_it_gave_this_session(gateway) -> None:
    """Hercules prints the device number, so the evidence identifies itself."""
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    device = device_number(anchor(gateway, token, session_id))

    assert device in DEVICES, (
        f"the host named a device outside the seven 3270 terminals its VTAM "
        f"definitions declare: {device}"
    )


def test_the_cursor_is_where_the_host_put_it(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    cursor = gateway.get(f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)).json()[
        "cursor"
    ]

    # One-based, and inside the negotiated geometry. Not asserted to an exact
    # position: that is the host's business and it may change between releases
    # of the distribution.
    assert 1 <= cursor["row"] <= 24
    assert 1 <= cursor["column"] <= 80


def test_reading_twice_does_not_advance_the_version_on_a_quiet_host(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    versions = [screen_version(gateway, token, session_id) for _ in range(4)]
    assert len(set(versions)) == 1, f"the screen version moved without the host writing: {versions}"


# -------------------------------------------------------- search and extraction


def test_search_and_extract_agree_on_real_host_text(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    anchor(gateway, token, session_id)

    found = do_action(gateway, token, session_id, {"action": "search", "text": BANNER})
    assert found.status_code == 200, found.text
    data = found.json()["data"]
    assert data["found"] is True, data
    hit = data["hits"][0]

    extracted = do_action(
        gateway,
        token,
        session_id,
        {
            "action": "extract",
            "region": {"row": hit["row"], "column": hit["column"], "length": len(BANNER)},
        },
    )
    assert extracted.status_code == 200, extracted.text
    assert extracted.json()["data"]["text"] == BANNER


def test_a_coordinate_outside_the_negotiated_geometry_is_refused(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    response = do_action(
        gateway,
        token,
        session_id,
        {"action": "extract", "region": {"row": 25, "column": 1, "length": 4}},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_COORDINATES"


def test_text_the_host_did_not_write_is_not_found(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    response = do_action(
        gateway,
        token,
        session_id,
        {"action": "search", "text": "THIS STRING IS NOT ON ANY TK5 SCREEN"},
    )
    assert response.status_code == 200
    assert response.json()["data"]["found"] is False


# ----------------------------------------------------------- a real interaction


def test_an_aid_carries_field_data_to_the_host_and_the_host_erases_it(gateway) -> None:
    """The one that matters.

    Type into the field a mainframe defined, send Enter, and watch the host
    take the text away. The proof is structural rather than textual, which is
    why it holds on a host whose messages are not deterministic: the gateway
    put `SBPROBE` in the buffer and nothing on this side of the socket clears
    a field on Enter -- 3270 transmits the modified field, it does not erase
    it. The text is gone because the host wrote the screen again.

    So this asserts three separate facts, in the order they become true: the
    value was in the buffer, the AID was transmitted, and afterwards the value
    is gone and the screen version has moved.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    anchor(gateway, token, session_id)

    _fill_the_panel_field(gateway, token, session_id, PROBE)
    before = screen_version(gateway, token, session_id)

    pressed = do_action(
        gateway,
        token,
        session_id,
        {"action": "pressKey", "key": "Enter"},
        timeoutMs=30_000,
        includeScreen=True,
        expectedScreenVersion=before,
    )
    assert pressed.status_code == 200, pressed.text
    result = pressed.json()

    execution = result["execution"]
    assert execution["outcome"] == "SUCCEEDED"
    assert execution["transmitted"] is True
    assert execution["transportConnected"] is True
    assert execution["terminalReady"] is True
    # Nothing evaluated an application condition, so the gateway does not
    # claim one held -- even though the host plainly did something.
    assert "applicationVerified" not in execution

    assert result["screenVersion"] > before, "the host wrote nothing"

    answer = "\n".join(result["screen"]["rows"])
    assert PROBE not in answer, (
        f"the host left the typed value in the field, so nothing here shows it "
        f"rewrote the screen; it was:\n{answer}"
    )
    # Nothing is asserted about what the host put there instead. On this host
    # that has been VTAM's panel, its rejection message, and a wholly erased
    # screen, all within one afternoon. The value being gone is the evidence;
    # what replaced it is the host's business.

    gateway.delete(f"/v1/mainframe/sessions/{session_id}", headers=auth(token))


def test_typing_transmits_nothing_until_a_key_is_pressed(gateway) -> None:
    """On a real host, as on the fixture: text is data.

    The field used here is the command field on VTAM's logon panel, which is a
    field a mainframe defined. A literal key name goes into it; if that became
    a keypress the host would act on it and the value would not still be
    sitting on the screen afterwards.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    anchor(gateway, token, session_id)

    moved = do_action(
        gateway,
        token,
        session_id,
        {
            "action": "setCursor",
            "row": PANEL_FIELD["row"],
            "column": PANEL_FIELD["column"],
        },
    )
    assert moved.status_code == 200, moved.text

    typed = do_action(gateway, token, session_id, {"action": "sendText", "text": "[Enter]"})
    assert typed.status_code == 200, typed.text
    assert typed.json()["execution"]["transmitted"] is False

    assert "[Enter]" in "\n".join(rows(gateway, token, session_id)), (
        "the text was not typed into the field"
    )


def test_waiting_for_text_the_host_wrote_succeeds(gateway) -> None:
    """A readiness predicate against text a mainframe put on the screen.

    The banner, because it is on both screens the host may open with -- see
    `test_the_starting_screen_is_whichever_of_two_the_host_chose`.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    response = do_action(
        gateway,
        token,
        session_id,
        {"action": "waitForText", "text": BANNER},
        timeoutMs=15_000,
    )
    assert response.status_code == 200, response.text
    assert response.json()["execution"]["outcome"] == "SUCCEEDED"
    assert response.json()["execution"]["applicationVerified"] is True


def test_waiting_for_text_the_host_will_never_write_times_out(gateway) -> None:
    """A real deadline against a real host, and a typed timeout.

    Not an ordinary success, and not a generic error: SCREEN_TIMEOUT, with
    `transmitted` false so the caller knows nothing was sent.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    response = do_action(
        gateway,
        token,
        session_id,
        {"action": "waitForText", "text": "NO MAINFRAME EVER WROTE THIS"},
        timeoutMs=4_000,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "TIMED_OUT"
    assert body["execution"]["outcome"] == "TIMED_OUT"
    assert body["execution"]["errorCode"] == "SCREEN_TIMEOUT"
    assert body["execution"]["transmitted"] is False


def test_a_stale_screen_version_is_refused_against_a_real_host(gateway) -> None:
    """Submit twice against the same measured version; the second is a conflict.

    The version is taken after the field is filled, so the first submission
    moves it. Pressing Enter against an unchanged screen would not, which is
    why this does not simply press Enter twice.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    anchor(gateway, token, session_id)
    _fill_the_panel_field(gateway, token, session_id, PROBE)
    version = screen_version(gateway, token, session_id)

    first = do_action(
        gateway,
        token,
        session_id,
        {"action": "pressKey", "key": "Enter"},
        timeoutMs=30_000,
        expectedScreenVersion=version,
    )
    assert first.status_code == 200, first.text
    assert screen_version(gateway, token, session_id) != version

    second = do_action(
        gateway,
        token,
        session_id,
        {"action": "pressKey", "key": "Enter"},
        timeoutMs=30_000,
        expectedScreenVersion=version,
    )
    assert second.status_code == 409
    assert second.json()["code"] == "SCREEN_VERSION_CONFLICT"


def test_a_local_key_transmits_nothing_to_the_host(gateway) -> None:
    """Tab moves the cursor on this side of the socket and nowhere else."""
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    before = screen_version(gateway, token, session_id)

    response = do_action(gateway, token, session_id, {"action": "pressKey", "key": "Tab"})
    assert response.status_code == 200, response.text
    assert response.json()["execution"]["transmitted"] is False
    assert screen_version(gateway, token, session_id) == before


# ----------------------------------------------------------------- the lifecycle


def test_closing_a_session_ends_it(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]

    closed = gateway.delete(f"/v1/mainframe/sessions/{session_id}", headers=auth(token))
    assert closed.status_code == 200
    assert closed.json()["state"] == "CLOSED"

    refused = do_action(gateway, token, session_id, {"action": "readScreen"})
    assert refused.status_code == 409
    assert refused.json()["code"] == "SESSION_CLOSED"


def test_sessions_can_be_created_repeatedly_on_the_same_target(gateway) -> None:
    """A closed session releases whatever the host gave it.

    Three in a row, each connecting, reaching the logon panel and closing. A
    terminal the gateway failed to release would show up here as a refusal, a
    hang, or a third attempt landing on a device still mid-conversation --
    which is what `anchor` fails on.
    """
    token = token_for(gateway)
    for attempt in range(3):
        created = create_session(gateway, token)
        assert created.status_code == 201, f"attempt {attempt}: {created.text}"
        session_id = created.json()["sessionId"]
        screen = anchor(gateway, token, session_id)
        assert BANNER in "\n".join(screen), f"attempt {attempt}: no host screen"
        assert (
            gateway.delete(f"/v1/mainframe/sessions/{session_id}", headers=auth(token)).status_code
            == 200
        )


def test_two_concurrent_sessions_get_their_own_terminals(gateway) -> None:
    """Two sessions, two Hercules devices, two independent screens.

    The host states which device each one got, so that is not inferred. Then
    both submit at once: if they shared a terminal, one would see the other's
    screen change and its own version would move without it having sent
    anything, which is the conflict the 200s below rule out.
    """
    token = token_for(gateway)
    created = [create_session(gateway, token) for _ in range(2)]
    assert [c.status_code for c in created] == [201, 201], [c.text for c in created]
    ids = [c.json()["sessionId"] for c in created]
    assert ids[0] != ids[1]

    pids = {gateway.app.state.components.supervisor.require(i).pid for i in ids}
    assert len(pids) == 2, "two sessions shared a worker process"

    devices = [device_number(anchor(gateway, token, i)) for i in ids]
    assert devices[0] != devices[1], f"the host gave both sessions {devices[0]}"

    values = {ids[0]: f"{PROBE}1", ids[1]: f"{PROBE}2"}
    for session_id, value in values.items():
        _fill_the_panel_field(gateway, token, session_id, value)
    versions = {i: screen_version(gateway, token, i) for i in ids}

    def press(session_id: str) -> Any:
        return do_action(
            gateway,
            token,
            session_id,
            {"action": "pressKey", "key": "Enter"},
            timeoutMs=30_000,
            expectedScreenVersion=versions[session_id],
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result() for f in [pool.submit(press, i) for i in ids]]

    assert [r.status_code for r in results] == [200, 200], [r.text for r in results]
    for session_id in ids:
        text = "\n".join(rows(gateway, token, session_id))
        assert values[session_id] not in text, (
            f"session {session_id} still shows what it typed, so its host did not answer:\n{text}"
        )
        gateway.delete(f"/v1/mainframe/sessions/{session_id}", headers=auth(token))


def test_the_session_reports_the_host_it_actually_reached(gateway, host_facts) -> None:
    """The record of what this run proved, and against what.

    A test result that does not say which system produced it is not evidence,
    so the suite asserts the connection facts it will be quoted on.
    """
    token = token_for(gateway)
    body = create_session(gateway, token).json()
    assert body["environment"] == "lab"
    assert body["targetId"] == "lab-mvs"

    status = gateway.app.state.components.supervisor.require(body["sessionId"]).session_id
    assert status == body["sessionId"]

    properties = do_action(gateway, token, body["sessionId"], {"action": "getProperties"}).json()[
        "data"
    ]["properties"]
    assert properties["geometry"] == {"rows": 24, "columns": 80}
    assert properties["codePage"] == "cp037"
    assert host_facts["port"] == 3270

    gateway.delete(f"/v1/mainframe/sessions/{body['sessionId']}", headers=auth(token))
