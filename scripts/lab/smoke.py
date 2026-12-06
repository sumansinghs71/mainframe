"""End-to-end smoke test over the public REST API.

Drives a real session through the gateway with `httpx`: issue a token, create
a session, read the screen, type, press Enter, wait for text, extract a
region, read the cursor and keyboard, then close. Every step prints what the
server actually returned.

It reports which kind of host it ran against, because that determines what the
result is evidence of. Against the protocol fixture it proves the adapter, the
worker, the policy path and the API. Against Hercules/MVS it is integration
evidence. The script does not decide that for you -- it prints what it
connected to.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import httpx

DEFAULT_SCOPES = [
    "mainframe:session",
    "mainframe:action",
    "screen:read",
    "screen:write",
    "mainframe:submit",
    "mainframe:admin",
]


class Smoke:
    def __init__(self, base_url: str, target_id: str, *, verbose: bool = True) -> None:
        self.base = base_url.rstrip("/")
        self.target_id = target_id
        self.verbose = verbose
        self.client = httpx.Client(timeout=60.0)
        self.token: str | None = None
        self.session_id: str | None = None
        self.failures: list[str] = []

    # ------------------------------------------------------------------ utils

    def step(self, name: str) -> None:
        print(f"\n--- {name} " + "-" * max(0, 60 - len(name)))  # noqa: T201

    def show(self, label: str, value: Any) -> None:
        if not self.verbose:
            return
        if isinstance(value, (dict, list)):
            print(f"{label}: {json.dumps(value, indent=2)[:1600]}")  # noqa: T201
        else:
            print(f"{label}: {value}")  # noqa: T201

    def expect(self, condition: bool, message: str) -> None:
        if condition:
            print(f"  PASS {message}")  # noqa: T201
        else:
            print(f"  FAIL {message}")  # noqa: T201
            self.failures.append(message)

    def headers(self) -> dict[str, str]:
        assert self.token is not None
        return {"Authorization": f"Bearer {self.token}"}

    def action(self, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        body: dict[str, Any] = {"params": params}
        body.update(kwargs)
        response = self.client.post(
            f"{self.base}/v1/mainframe/sessions/{self.session_id}/actions",
            json=body,
            headers=self.headers(),
        )
        return {"status": response.status_code, "body": response.json()}

    # ------------------------------------------------------------------- steps

    def run(self) -> int:
        self.step("health")
        live = self.client.get(f"{self.base}/health/live")
        self.show("GET /health/live", live.json())
        self.expect(live.status_code == 200, "the gateway is live")

        ready = self.client.get(f"{self.base}/health/ready")
        self.show("GET /health/ready", ready.json())

        self.step("authentication")
        anonymous = self.client.get(f"{self.base}/v1/mainframe/capabilities")
        self.show("GET /capabilities with no token", anonymous.json())
        self.expect(anonymous.status_code == 401, "an unauthenticated request is refused")

        token_response = self.client.post(
            f"{self.base}/dev/token", json={"tenant": "lab", "scopes": DEFAULT_SCOPES}
        )
        if token_response.status_code != 200:
            print(f"  FAIL cannot get a development token: {token_response.text}")  # noqa: T201
            return 1
        self.token = token_response.json()["accessToken"]
        self.expect(True, "a development token was issued")

        self.step("capabilities")
        caps = self.client.get(
            f"{self.base}/v1/mainframe/capabilities", headers=self.headers()
        ).json()
        self.show("terminal library", caps["terminalLibrary"])
        self.show("authorized targets", caps["targets"])
        self.expect(
            any(t["targetId"] == self.target_id for t in caps["targets"]),
            f"target {self.target_id} is authorized for this caller",
        )

        self.step("create session")
        created = self.client.post(
            f"{self.base}/v1/mainframe/sessions",
            json={
                "targetId": self.target_id,
                "clientSessionId": "smoke-1",
                "terminal": {"deviceType": "IBM-3278-2-E"},
                "options": {"connectTimeoutMs": 20000, "idleTimeoutSeconds": 300},
            },
            headers=self.headers(),
        )
        self.show("POST /sessions", created.json())
        if created.status_code != 201:
            print("  FAIL session creation failed; stopping")  # noqa: T201
            return 1
        body = created.json()
        self.session_id = body["sessionId"]
        self.expect(body["state"] == "READY", "the session reached READY")
        self.expect(
            body["authentication"]["gatewayAuthenticated"] is True
            and body["authentication"]["hostAuthenticated"] is False,
            "gateway authentication and host authentication are reported separately",
        )
        properties = body.get("terminal") or {}
        self.show("negotiated terminal", properties)

        self.step("read screen")
        screen = self.client.get(
            f"{self.base}/v1/mainframe/sessions/{self.session_id}/screen?includeFields=true",
            headers=self.headers(),
        ).json()
        self.show("geometry", screen["geometry"])
        self.show("cursor", screen["cursor"])
        self.show("keyboard", screen["keyboard"])
        print("  screen:")  # noqa: T201
        for index, row in enumerate(screen["rows"], start=1):
            if row.strip():
                print(f"   {index:3d} | {row}")  # noqa: T201
        self.expect(
            any(row.strip() for row in screen["rows"]),
            "the host sent a screen with content on it",
        )
        self.expect(screen["keyboard"] == "UNLOCKED", "the keyboard is unlocked")
        input_fields = [f for f in (screen.get("fields") or []) if not f["protected"]]
        self.show("input fields", input_fields[:4])
        hidden = [f for f in (screen.get("fields") or []) if f["hidden"]]
        if hidden:
            self.expect(
                screen["redactedRegions"] >= 1,
                f"{screen['redactedRegions']} non-display field(s) were masked before the "
                "snapshot left the worker",
            )

        version = screen["screenVersion"]

        self.step("text and keys are different inputs")
        literal = self.action({"action": "sendText", "text": "[Enter]"})
        self.show("sendText '[Enter]'", literal["body"]["execution"])
        self.expect(
            literal["status"] == 200
            and literal["body"]["execution"]["transmitted"] is False,
            "sendText transmits nothing, even when the text spells a key name",
        )

        self.step("type and submit")
        if not input_fields:
            print("  SKIP no unprotected field on this screen to type into")  # noqa: T201
        else:
            field = input_fields[0]
            cursor = self.action(
                {"action": "setCursor", "row": field["row"], "column": field["column"]}
            )
            self.expect(cursor["status"] == 200, "the cursor moved to an input field")
            typed = self.action({"action": "sendText", "text": "SMOKE42"})
            self.expect(typed["status"] == 200, "text was typed into the field")

        fresh = self.client.get(
            f"{self.base}/v1/mainframe/sessions/{self.session_id}/screen",
            headers=self.headers(),
        ).json()
        version = fresh["screenVersion"]
        self.show("screen version before submitting", version)

        enter = self.action(
            {"action": "pressKey", "key": "Enter"},
            timeoutMs=20000,
            includeScreen=True,
            expectedScreenVersion=version,
        )
        self.show("pressKey Enter -> execution", enter["body"]["execution"])
        if enter["status"] == 200:
            self.expect(
                enter["body"]["execution"]["transmitted"] is True,
                "Enter was transmitted to the host",
            )
            self.expect(
                enter["body"]["screenVersion"] > version,
                f"the screen version advanced from {version} to "
                f"{enter['body']['screenVersion']} because the host wrote",
            )
            after = enter["body"].get("screen") or {}
            if after.get("rows"):
                print("  screen after Enter:")  # noqa: T201
                for index, row in enumerate(after["rows"], start=1):
                    if row.strip():
                        print(f"   {index:3d} | {row}")  # noqa: T201
        elif enter["body"].get("code") == "UNKNOWN_OUTCOME":
            print(  # noqa: T201
                "  NOTE Enter was transmitted and the result was not observed. That is "
                "UNKNOWN_OUTCOME, not a failure, and the gateway will not retry it."
            )
        else:
            self.expect(False, f"Enter failed: {enter['body']}")

        self.step("stale screen version is refused")
        stale = self.action(
            {"action": "pressKey", "key": "Enter"}, expectedScreenVersion=version
        )
        self.show("pressKey with a stale version", stale["body"])
        self.expect(
            stale["status"] == 409 and stale["body"].get("code") == "SCREEN_VERSION_CONFLICT",
            "a submit against a screen that has moved on is refused",
        )

        self.step("search and extract")
        current = self.client.get(
            f"{self.base}/v1/mainframe/sessions/{self.session_id}/screen",
            headers=self.headers(),
        ).json()
        needle = next(
            (row.strip().split()[0] for row in current["rows"] if row.strip()), None
        )
        if needle:
            found = self.action({"action": "search", "text": needle})
            self.show(f"search {needle!r}", found["body"]["data"])
            self.expect(
                found["body"]["data"]["found"] is True,
                f"search located {needle!r} on the screen",
            )
            hit = found["body"]["data"]["hits"][0]
            extracted = self.action(
                {
                    "action": "extract",
                    "region": {"row": hit["row"], "column": hit["column"], "length": len(needle)},
                }
            )
            self.show("extract that region", extracted["body"]["data"])
            self.expect(
                extracted["body"]["data"]["text"] == needle,
                "a coordinate extraction returned exactly what search reported",
            )

        self.step("coordinate validation")
        bad = self.action({"action": "extract", "region": {"row": 999, "column": 1, "length": 4}})
        self.show("extract at row 999", bad["body"])
        self.expect(
            bad["status"] == 400,
            "a coordinate outside the negotiated geometry is a typed error",
        )

        self.step("wait for text")
        waited = self.action(
            {"action": "waitForText", "text": needle or "READY"}, timeoutMs=5000
        )
        self.show("waitForText", waited["body"]["execution"])
        self.expect(waited["status"] == 200, "waitForText was satisfied")

        self.step("cross-session isolation")
        other = self.client.post(
            f"{self.base}/dev/token", json={"tenant": "other-tenant", "scopes": DEFAULT_SCOPES}
        ).json()["accessToken"]
        peek = self.client.get(
            f"{self.base}/v1/mainframe/sessions/{self.session_id}",
            headers={"Authorization": f"Bearer {other}"},
        )
        self.show("another tenant reading this session", peek.json())
        self.expect(
            peek.status_code == 404,
            "another tenant gets 404, not 403: the id is not confirmed to exist",
        )

        self.step("close")
        closed = self.client.delete(
            f"{self.base}/v1/mainframe/sessions/{self.session_id}", headers=self.headers()
        ).json()
        self.show("DELETE /sessions", {"state": closed["state"]})
        self.expect(closed["state"] == "CLOSED", "the session closed")

        gone = self.action({"action": "readScreen"})
        self.expect(
            gone["status"] in (404, 409), "a closed session will not execute actions"
        )

        print("\n" + "=" * 68)  # noqa: T201
        if self.failures:
            print(f"SMOKE FAILED: {len(self.failures)} check(s) did not pass")  # noqa: T201
            for failure in self.failures:
                print(f"  - {failure}")  # noqa: T201
            return 1
        print("SMOKE PASSED")  # noqa: T201
        print(  # noqa: T201
            f"Target: {self.target_id}. What this proves depends on what that target is:\n"
            "  lab-protocol-fixture -> the API, policy, worker and adapter over a real\n"
            "    socket and a real 3270 datastream. NOT integration evidence.\n"
            "  lab-mvs              -> a real host operating system. Integration evidence."
        )
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--target-id", default="lab-protocol-fixture")
    args = parser.parse_args()
    smoke = Smoke(args.base_url, args.target_id)
    try:
        return smoke.run()
    finally:
        smoke.client.close()


if __name__ == "__main__":
    sys.exit(main())
