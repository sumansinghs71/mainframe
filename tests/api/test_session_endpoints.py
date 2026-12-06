"""The REST surface, end to end, against a protocol fixture.

These go through the real API, the real policy layer, a real worker process
and a real socket. They are not integration evidence: no host operating
system is involved.
"""

from __future__ import annotations

from typing import Any

import pytest

from conftest import auth, create_session, do_action, token_for

pytestmark = pytest.mark.protocol


def screen_version(client: Any, token: str, session_id: str) -> int:
    response = client.get(f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token))
    assert response.status_code == 200, response.text
    return int(response.json()["screenVersion"])


def press(client: Any, token: str, session_id: str, key: str, **extra: Any) -> Any:
    """Press a key, supplying the screen version the gateway requires.

    Every AID key needs ``expectedScreenVersion``: a submitting key is the one
    action that cannot be taken back, so the gateway refuses to send one
    against a screen the caller has not actually measured.
    """
    return do_action(
        client,
        token,
        session_id,
        {"action": "pressKey", "key": key},
        timeoutMs=10_000,
        expectedScreenVersion=screen_version(client, token, session_id),
        **extra,
    )


def test_create_read_and_close(gateway, protocol_server) -> None:
    token = token_for(gateway)
    created = create_session(gateway, token, clientSessionId="c-1")
    assert created.status_code == 201, created.text
    body = created.json()

    assert body["state"] == "READY"
    assert body["sessionId"].startswith("ses_")
    assert body["clientSessionId"] == "c-1"
    assert body["sessionId"] != body["clientSessionId"]
    assert body["environment"] == "lab"
    assert body["policyVersion"] == "test-v1"

    # The two authentication facts stay separate.
    assert body["authentication"]["gatewayAuthenticated"] is True
    assert body["authentication"]["hostAuthenticated"] is False

    terminal = body["terminal"]
    assert terminal["requestedDeviceType"] == "IBM-3278-2-E"
    assert terminal["tn3270e"] is True
    assert terminal["geometry"] == {"rows": 24, "columns": 80}
    assert terminal["secure"] is False

    session_id = body["sessionId"]
    screen = gateway.get(
        f"/v1/mainframe/sessions/{session_id}/screen?includeFields=true",
        headers=auth(token),
    )
    assert screen.status_code == 200
    snapshot = screen.json()
    assert snapshot["geometry"] == {"rows": 24, "columns": 80}
    assert snapshot["cursor"] == {"row": 5, "column": 20}
    assert snapshot["keyboard"] == "UNLOCKED"
    assert len(snapshot["rows"]) == 24
    assert "FIXTURE TERMINAL SERVICE" in snapshot["rows"][0]
    assert snapshot["fingerprint"]

    closed = gateway.delete(f"/v1/mainframe/sessions/{session_id}", headers=auth(token))
    assert closed.status_code == 200
    assert closed.json()["state"] == "CLOSED"


def test_creation_is_idempotent_on_the_client_session_id(gateway) -> None:
    token = token_for(gateway)
    first = create_session(gateway, token, clientSessionId="same")
    second = create_session(gateway, token, clientSessionId="same")
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["sessionId"] == second.json()["sessionId"]


def test_a_client_session_id_does_not_cross_tenants(
    gateway, gateway_factory, protocol_server
) -> None:
    """Two tenants may both pick the same correlation id."""
    lab = token_for(gateway, tenant="lab")
    created = create_session(gateway, lab, clientSessionId="shared-name")
    assert created.status_code == 201
    # The other tenant is not authorized for this target at all, which is the
    # first line of defence; the scoping of the lookup is tested directly in
    # tests/unit/test_lifecycle.py.
    other = token_for(gateway, tenant="not-lab")
    refused = create_session(gateway, other, clientSessionId="shared-name")
    assert refused.status_code == 403


def test_text_then_enter_round_trips_through_the_host(gateway, protocol_server) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]

    do_action(gateway, token, session_id, {"action": "setCursor", "row": 5, "column": 20})
    typed = do_action(gateway, token, session_id, {"action": "sendText", "text": "APITEST"})
    assert typed.status_code == 200
    assert typed.json()["execution"]["transmitted"] is False
    assert protocol_server.server.inbound == [], "typing transmits nothing"

    version = gateway.get(
        f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)
    ).json()["screenVersion"]

    pressed = do_action(
        gateway,
        token,
        session_id,
        {"action": "pressKey", "key": "Enter"},
        timeoutMs=10_000,
        includeScreen=True,
        expectedScreenVersion=version,
    )
    assert pressed.status_code == 200, pressed.text
    result = pressed.json()
    assert result["execution"]["outcome"] == "SUCCEEDED"
    assert result["execution"]["transmitted"] is True
    assert result["execution"]["transportConnected"] is True
    assert result["screenVersion"] > version

    # The fixture decoded EBCDIC and saw the text, so the round trip is real.
    assert [r.text() for r in protocol_server.server.inbound] == ["APITEST"]
    assert any("ECHO APITEST" in row for row in result["screen"]["rows"])


def test_application_verified_is_null_unless_a_condition_was_evaluated(gateway) -> None:
    """A successful transmit is not evidence a business operation happened."""
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]

    pressed = press(gateway, token, session_id, "Enter")
    assert pressed.status_code == 200
    assert "applicationVerified" not in pressed.json()["execution"]

    checked = do_action(
        gateway,
        token,
        session_id,
        {
            "action": "waitForCondition",
            "operator": "all",
            "predicates": [
                {"kind": "keyboardUnlocked"},
                {"kind": "textPresent", "text": "ECHO"},
            ],
        },
        timeoutMs=5_000,
    )
    assert checked.status_code == 200, checked.text
    assert checked.json()["execution"]["applicationVerified"] is True


def test_the_three_waiting_actions_make_three_different_claims(gateway) -> None:
    """Which of them may say an application condition held, and which may not.

    `waitForText` is `waitForCondition` with one text predicate, so it makes
    the same claim. `waitForScreenChange` does not: "the host wrote something"
    is an observation about the terminal, and a caller that has not said what
    it expects has had nothing verified on its behalf. These three were
    briefly inconsistent -- the first reported null while its one-predicate
    equivalent reported true -- so the distinction is pinned here.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]

    press(gateway, token, session_id, "Enter")

    found = do_action(
        gateway,
        token,
        session_id,
        {"action": "waitForText", "text": "ECHO"},
        timeoutMs=5_000,
    )
    assert found.status_code == 200, found.text
    assert found.json()["execution"]["applicationVerified"] is True

    changed = do_action(
        gateway,
        token,
        session_id,
        {"action": "waitForScreenChange", "fromScreenVersion": 1},
        timeoutMs=5_000,
    )
    assert changed.status_code == 200, changed.text
    assert "applicationVerified" not in changed.json()["execution"]


def test_stale_screen_version_is_a_conflict(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    version = gateway.get(
        f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)
    ).json()["screenVersion"]

    first = do_action(
        gateway,
        token,
        session_id,
        {"action": "pressKey", "key": "Enter"},
        timeoutMs=10_000,
        expectedScreenVersion=version,
    )
    assert first.status_code == 200

    second = do_action(
        gateway,
        token,
        session_id,
        {"action": "pressKey", "key": "Enter"},
        timeoutMs=10_000,
        expectedScreenVersion=version,
    )
    assert second.status_code == 409
    assert second.json()["code"] == "SCREEN_VERSION_CONFLICT"


def test_reading_twice_does_not_advance_the_screen_version(gateway) -> None:
    """The version tracks the host, not API traffic."""
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    versions = [
        gateway.get(f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)).json()[
            "screenVersion"
        ]
        for _ in range(4)
    ]
    assert len(set(versions)) == 1


def test_search_and_extract(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]

    found = do_action(gateway, token, session_id, {"action": "search", "text": "SCREEN ONE"})
    assert found.status_code == 200
    data = found.json()["data"]
    assert data["found"] is True
    assert data["hits"] == [{"row": 1, "column": 60, "text": "SCREEN ONE"}]

    extracted = do_action(
        gateway,
        token,
        session_id,
        {"action": "extract", "region": {"row": 1, "column": 60, "length": 10}},
    )
    assert extracted.json()["data"]["text"] == "SCREEN ONE"

    anchored = do_action(
        gateway,
        token,
        session_id,
        {
            "action": "extract",
            "anchor": "VALUE",
            "anchorOffsetColumns": 13,
            "anchorLength": 1,
        },
    )
    assert anchored.status_code == 200


def test_get_fields_reports_editability(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    response = do_action(gateway, token, session_id, {"action": "getFields", "editableOnly": True})
    assert response.status_code == 200
    fields = response.json()["data"]["fields"]
    assert fields
    assert all(not f["protected"] for f in fields)


def test_get_properties_reports_what_was_negotiated(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    response = do_action(gateway, token, session_id, {"action": "getProperties"})
    properties = response.json()["data"]["properties"]
    assert properties["tn3270e"] is True
    assert properties["deviceType"] == "IBM-3278-2-E"
    assert properties["codePage"] == "cp037"


def test_pf_navigation_through_the_api(gateway, protocol_server) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]

    press(gateway, token, session_id, "PF8")
    screen = gateway.get(f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)).json()
    assert any("SCREEN THREE" in row for row in screen["rows"])

    press(gateway, token, session_id, "PF3")
    screen = gateway.get(f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)).json()
    assert any("SCREEN ONE" in row for row in screen["rows"])
    assert [r.key_name for r in protocol_server.server.inbound] == ["PF8", "PF3"]


def test_invalid_coordinates_are_a_typed_four_hundred(gateway) -> None:
    """Not a 200 carrying a FAILED outcome.

    An ActionResponse has to state transportConnected and terminalReady, and
    on this path nothing observed either, so reporting them would be the
    gateway claiming a fact it does not have.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    response = do_action(
        gateway,
        token,
        session_id,
        {"action": "extract", "region": {"row": 99, "column": 1, "length": 4}},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_COORDINATES"


def test_a_protected_field_cannot_be_written_to(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    response = do_action(
        gateway,
        token,
        session_id,
        {"action": "fillField", "row": 5, "column": 2, "value": "X"},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "FIELD_PROTECTED"


def test_fill_field_validates_length_and_numeric_fields(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]

    # The COUNT field's extent runs from its own first cell to the next field
    # attribute, which is 19 cells -- not the 6 the fixture happens to write
    # into it. The length the gateway enforces is the negotiated extent.
    too_long = do_action(
        gateway,
        token,
        session_id,
        {"action": "fillField", "row": 9, "column": 20, "value": "1" * 20},
    )
    assert too_long.status_code == 400
    assert "the field holds 19" in too_long.json()["message"]

    not_numeric = do_action(
        gateway,
        token,
        session_id,
        {"action": "fillField", "row": 9, "column": 20, "value": "ABC"},
    )
    assert not_numeric.status_code == 400
    assert "numeric" in not_numeric.json()["message"]

    ok = do_action(
        gateway,
        token,
        session_id,
        {"action": "fillField", "row": 9, "column": 20, "value": "42"},
    )
    assert ok.status_code == 200


def test_fill_field_refuses_a_screen_that_changed(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    fingerprint = gateway.get(
        f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)
    ).json()["fingerprint"]

    press(gateway, token, session_id, "Enter")

    response = do_action(
        gateway,
        token,
        session_id,
        {
            "action": "fillField",
            "row": 5,
            "column": 20,
            "value": "X",
            "expectedFieldFingerprint": fingerprint,
        },
    )
    assert response.status_code == 409
    assert response.json()["code"] == "SCREEN_VERSION_CONFLICT"


def test_a_missing_field_is_reported_as_missing(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    response = do_action(
        gateway,
        token,
        session_id,
        {"action": "clearField", "row": 2, "column": 2},
    )
    assert response.status_code == 404
    assert response.json()["code"] == "FIELD_NOT_FOUND"


def test_a_non_display_field_is_never_extracted(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    do_action(gateway, token, session_id, {"action": "setCursor", "row": 7, "column": 20})
    do_action(gateway, token, session_id, {"action": "sendText", "text": "HUNTER2"})

    response = do_action(
        gateway,
        token,
        session_id,
        {"action": "extract", "fieldAt": {"row": 7, "column": 20}},
    )
    assert response.status_code == 403

    screen = gateway.get(f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)).json()
    assert "HUNTER2" not in "\n".join(screen["rows"])
    assert screen["redactedRegions"] >= 1


def test_wait_for_text_that_never_appears_times_out_as_a_screen_timeout(
    gateway,
) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    response = do_action(
        gateway,
        token,
        session_id,
        {"action": "waitForText", "text": "THIS TEXT IS NOT ON ANY SCREEN"},
        timeoutMs=800,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "TIMED_OUT"
    assert body["execution"]["outcome"] == "TIMED_OUT"
    assert body["execution"]["errorCode"] == "SCREEN_TIMEOUT"
    assert body["execution"]["transmitted"] is False


def test_a_closed_session_executes_nothing(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    gateway.delete(f"/v1/mainframe/sessions/{session_id}", headers=auth(token))
    response = do_action(gateway, token, session_id, {"action": "readScreen"})
    assert response.status_code == 409
    assert response.json()["code"] == "SESSION_CLOSED"


def test_closing_twice_is_idempotent(gateway) -> None:
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    assert (
        gateway.delete(f"/v1/mainframe/sessions/{session_id}", headers=auth(token)).status_code
        == 200
    )
    assert (
        gateway.delete(f"/v1/mainframe/sessions/{session_id}", headers=auth(token)).status_code
        == 200
    )


def test_quota_is_enforced_per_tenant(gateway_factory, protocol_server) -> None:
    client = gateway_factory(protocol_server.port, maxSessions=2)
    token = token_for(client)
    created = [create_session(client, token) for _ in range(3)]
    assert [r.status_code for r in created[:2]] == [201, 201]
    assert created[2].status_code == 429
    assert created[2].json()["code"] == "QUOTA_EXCEEDED"
    for response in created[:2]:
        client.delete(
            f"/v1/mainframe/sessions/{response.json()['sessionId']}",
            headers=auth(token),
        )


def test_correlation_id_is_echoed(gateway) -> None:
    token = token_for(gateway, scopes=["mainframe:session"])
    response = gateway.get(
        "/v1/mainframe/sessions/ses_doesnotexist",
        headers={**auth(token), "X-Correlation-Id": "abc-123"},
    )
    assert response.status_code == 404
    assert response.headers["X-Correlation-Id"] == "abc-123"
    assert response.json()["correlationId"] == "abc-123"


def test_a_region_extract_cannot_read_a_password_field(gateway) -> None:
    """Redaction is not a property of one endpoint.

    extract with an explicit region never sees the field list, so if redaction
    depended on the caller asking for fields, this is the request that would
    walk straight past it.
    """
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    do_action(gateway, token, session_id, {"action": "setCursor", "row": 7, "column": 20})
    do_action(gateway, token, session_id, {"action": "sendText", "text": "HUNTER2"})

    region = do_action(
        gateway,
        token,
        session_id,
        {
            "action": "extract",
            "region": {"row": 7, "column": 20, "length": 7},
            "trim": False,
        },
    )
    assert region.status_code == 200
    assert region.json()["data"]["text"] == "*******"

    row = do_action(
        gateway,
        token,
        session_id,
        {"action": "extract", "toEndOfLine": {"row": 7, "column": 1}},
    )
    assert "HUNTER2" not in row.json()["data"]["text"]

    hit = do_action(gateway, token, session_id, {"action": "search", "text": "HUNTER2"})
    assert hit.json()["data"]["found"] is False, "search must not confirm a secret either"


def test_an_expected_field_fingerprint_matches_the_one_the_caller_was_given(
    gateway,
) -> None:
    """The fingerprint a client holds and the one the engine checks are the same bytes."""
    token = token_for(gateway)
    session_id = create_session(gateway, token).json()["sessionId"]
    do_action(gateway, token, session_id, {"action": "setCursor", "row": 7, "column": 20})
    do_action(gateway, token, session_id, {"action": "sendText", "text": "SECRET"})

    fingerprint = gateway.get(
        f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token)
    ).json()["fingerprint"]

    response = do_action(
        gateway,
        token,
        session_id,
        {
            "action": "fillField",
            "row": 5,
            "column": 20,
            "value": "OK",
            "expectedFieldFingerprint": fingerprint,
        },
    )
    assert response.status_code == 200, response.text
