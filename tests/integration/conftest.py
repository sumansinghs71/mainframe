"""Fixtures for the real-host suite.

Everything here talks to an actual MVS 3.8J system under Hercules. There is no
fallback: if the host is not answering these tests fail, loudly, rather than
quietly passing against something else. `scripts/lab/integration.sh` probes
the port first and reports the stage as NOT EXECUTED when nothing is there, so
a failure here means the host went away mid-run, which is worth knowing.
"""

from __future__ import annotations

import json
import os
import re
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

HOST = os.environ.get("MFG_LAB_TN3270_HOST", "127.0.0.1")
PORT = int(os.environ.get("MFG_LAB_TN3270_PORT", "3270"))

#: The device type the lab host actually accepts. Hercules' integrated 3270
#: server negotiates plain TN3270 (TERMINAL-TYPE), not TN3270E, so the suite
#: asks for a plain 3278-2. Asking for the -E variant also connects, and
#: `terminal.tn3270e` then correctly reports false; that case has its own test.
DEVICE_TYPE = "IBM-3278-2"

DEV_SECRET = "test-only-secret-0123456789abcdef0123456789"
ALL_SCOPES = [
    "mainframe:session",
    "mainframe:action",
    "screen:read",
    "screen:write",
    "mainframe:submit",
    "mainframe:admin",
]


def require_host() -> None:
    """Fail with a usable message if the mainframe is not there."""
    try:
        with socket.create_connection((HOST, PORT), timeout=5):
            return
    except OSError as exc:
        raise AssertionError(
            f"no TN3270 host on {HOST}:{PORT} ({exc}). These tests do not run "
            "against a substitute. Start the lab with `make lab-up` (see "
            "lab/hercules/README.md) and check it with `make lab-health`."
        ) from exc


@pytest.fixture(scope="session", autouse=True)
def _host_is_present() -> None:
    require_host()


@pytest.fixture(scope="session")
def host_facts() -> dict[str, Any]:
    """What this run was executed against, for the verification record.

    Recorded rather than assumed: "TK5" is not a version, and a result that
    does not say which system produced it is not evidence.
    """
    return {
        "host": HOST,
        "port": PORT,
        "deviceTypeRequested": DEVICE_TYPE,
        "image": os.environ.get("MFG_LAB_HERCULES_IMAGE", "<not recorded>"),
    }


@pytest.fixture
def gateway(tmp_path: Path) -> Iterator[Any]:
    """A gateway configured for the real host, with its own policy document."""
    from fastapi.testclient import TestClient

    from mainframe_gateway.api.app import create_app
    from mainframe_gateway.config.settings import Settings

    policy = tmp_path / "policy.integration.json"
    policy.write_text(
        json.dumps(
            {
                "version": "integration-v1",
                "targets": [
                    {
                        "targetId": "lab-mvs",
                        "host": HOST,
                        "port": PORT,
                        "tls": "plaintext",
                        "environment": "lab",
                        "tenants": ["lab"],
                        "principals": ["*"],
                        "allowedHostnames": [HOST, "localhost"],
                        "allowedNetworks": ["127.0.0.0/8"],
                        "deviceTypes": ["IBM-3278-2", "IBM-3278-2-E", "IBM-3279-2-E"],
                        "allowedActions": ["*"],
                        "maxSessions": 4,
                        "requireExpectedScreenVersionFor": [],
                        "requireApprovalFor": [],
                    }
                ],
            }
        )
    )

    settings = Settings(
        environment="development",
        mode="standalone",
        dev_auth_enabled=True,
        dev_auth_secret=DEV_SECRET,
        policy_file=policy,
        allow_private_destinations=True,
        max_sessions_total=6,
        max_sessions_per_tenant=4,
        # A real mainframe under emulation is not a loopback fixture. IPL is
        # finished by the time these run, but VTAM still takes its time.
        connect_timeout_ms=30_000,
        readiness_timeout_ms=30_000,
        max_action_timeout_ms=60_000,
        audit_sink="none",
    )
    client = TestClient(create_app(settings))
    client.__enter__()
    try:
        yield client
    finally:
        client.__exit__(None, None, None)


def token_for(client: Any, *, tenant: str = "lab", subject: str = "integration") -> str:
    response = client.post(
        "/dev/token",
        json={"subject": subject, "tenant": tenant, "scopes": ALL_SCOPES},
    )
    assert response.status_code == 200, response.text
    return str(response.json()["accessToken"])


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def create_session(client: Any, token: str, **body: Any) -> Any:
    payload: dict[str, Any] = {
        "targetId": "lab-mvs",
        "terminal": {"deviceType": DEVICE_TYPE},
    }
    payload.update(body)
    return client.post("/v1/mainframe/sessions", json=payload, headers=auth(token))


def do_action(
    client: Any, token: str, session_id: str, params: dict[str, Any], **extra: Any
) -> Any:
    body: dict[str, Any] = {"params": params}
    body.setdefault("timeoutMs", 30_000)
    body.update(extra)
    return client.post(
        f"/v1/mainframe/sessions/{session_id}/actions", json=body, headers=auth(token)
    )


def screen_version(client: Any, token: str, session_id: str) -> int:
    response = client.get(f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token))
    assert response.status_code == 200, response.text
    return int(response.json()["screenVersion"])


#: Text on every screen either Hercules or VTAM writes to an unowned
#: terminal on this distribution, and on no screen inside an application.
BANNER = "The MVS 3.8j"

#: The command field on the distribution's VTAM logon panel, which is the
#: screen `anchor` establishes.
LOGON_PANEL = "Logon ===>"

#: Where that panel's one input field is, measured. Asserted rather than
#: discovered so that a distribution change is a failure and not a silently
#: different test.
PANEL_FIELD = {"row": 23, "column": 12, "length": 128}

#: The seven 3270 terminals this distribution's VTAM definitions declare.
DEVICES = tuple(f"00C{unit}" for unit in range(7))

#: The two forms the host writes the device address in, each tied to the row
#: it appears on so that a time or a version number cannot be mistaken for
#: one. Hercules' welcome screen says ``Device number : 0:00C0`` -- channel
#: and a four-digit unit. VTAM's panel says ``Terminal   CUU0C0``, which is
#: the same device in three digits. Both are normalised to ``00C0``.
DEVICE_PATTERNS = (
    ("Device number", re.compile(r"\d:([0-9A-F]{3,4})\b")),
    ("Terminal", re.compile(r"CUU([0-9A-F]{3,4})\b")),
)


def device_number(screen: list[str]) -> str:
    """The device Hercules gave this session, as ``00C0``.

    The host prints it, which makes "these two sessions got different
    terminals" something the host itself states rather than something
    inferred from the contents of their screens.
    """
    for row in screen:
        for label, pattern in DEVICE_PATTERNS:
            if label not in row:
                continue
            match = pattern.search(row)
            if match:
                return f"{int(match.group(1), 16):04X}"
    raise AssertionError("no device number on this screen:\n" + "\n".join(screen))


def anchor(client: Any, token: str, session_id: str) -> list[str]:
    """Put the terminal on a known screen, and return it.

    **A real host does not hand out a fixed starting screen.** A new
    connection gets Hercules' own welcome screen, or VTAM's logon panel once
    VTAM has acquired that terminal; both were observed on this lab within
    minutes of each other. So no test here assumes the screen it was given.

    Clear is the anchor. Measured on this distribution: from either starting
    screen it produces the VTAM logon panel, with the banner on it and exactly
    one input field, at the same coordinates every time. Everything downstream
    starts from here.

    Its *contents* are still not fixed -- the panel carries the host's clock --
    so this returns the screen for callers to read rather than letting them
    assume one.

    What this cannot recover from is a terminal some application still owns.
    Once a device has been handed to TCAS it keeps that session across
    disconnects and Clear does not take it back, which is why no test in this
    suite issues a VTAM `LOGON`. A failure here means a device was left that
    way and the lab needs re-IPLing.
    """
    version = screen_version(client, token, session_id)
    cleared = do_action(
        client,
        token,
        session_id,
        {"action": "pressKey", "key": "Clear"},
        expectedScreenVersion=version,
    )
    assert cleared.status_code == 200, cleared.text

    response = client.get(
        f"/v1/mainframe/sessions/{session_id}/screen?includeFields=true",
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    screen = response.json()
    text = "\n".join(screen["rows"])

    assert LOGON_PANEL in text and BANNER in text, (
        "Clear did not produce this distribution's VTAM logon panel, so the "
        "terminal is not in a state these tests describe. The usual cause is a "
        "device left inside an application by an earlier run, which survives "
        "disconnect and which Clear cannot undo. Re-IPL the lab:\n\n"
        "    make lab-down && make lab-up\n\n"
        f"the screen was:\n{text}"
    )

    editable = [f for f in screen["fields"] if not f["protected"]]
    assert len(editable) == 1, f"the panel should have one input field: {editable}"
    assert {k: editable[0][k] for k in PANEL_FIELD} == PANEL_FIELD, editable[0]

    return [str(r) for r in screen["rows"]]


def rows(client: Any, token: str, session_id: str) -> list[str]:
    response = client.get(f"/v1/mainframe/sessions/{session_id}/screen", headers=auth(token))
    assert response.status_code == 200, response.text
    return [str(r) for r in response.json()["rows"]]
