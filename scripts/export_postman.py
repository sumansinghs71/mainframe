"""Generate examples/postman/ from the committed OpenAPI document.

    make postman

Written as a program rather than typed as JSON for the same reason
`docs/api/openapi.json` is generated: a hand-maintained copy of a contract
drifts from it, and a collection whose bodies the server rejects is worse
than no collection. Every path and method written here is checked against
`docs/api/openapi.json` before anything is written, and the descriptions
carry the behaviour that surprised somebody on a real host -- which is the
part a generated-from-spec collection cannot give you.

The companion is `scripts/verification/run_postman.py`, which fires every
request in the result at a running gateway. Nothing here claims the
collection works; that does, by sending it.
"""

from __future__ import annotations

import json
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "examples" / "postman"
SPEC = json.loads((REPO / "docs" / "api" / "openapi.json").read_text())

#: The gateway's own default is 8080, so that is what a fresh import gets.
#: Override the variable in Postman, or run with MFG_PORT to match it.
BASE_URL = "http://127.0.0.1:8080"


def req(
    name: str,
    method: str,
    path: str,
    *,
    body: dict | None = None,
    query: list[tuple[str, str]] | None = None,
    desc: str = "",
    tests: str = "",
    prerequest: str = "",
    auth_none: bool = False,
    headers: list[tuple[str, str]] | None = None,
):
    raw = "{{baseUrl}}" + path
    if query:
        raw += "?" + "&".join(f"{k}={v}" for k, v in query)
    url: dict = {
        "raw": raw,
        "host": ["{{baseUrl}}"],
        "path": [p for p in path.split("/") if p],
    }
    if query:
        url["query"] = [{"key": k, "value": v} for k, v in query]

    request: dict = {
        "method": method,
        "header": [{"key": k, "value": v} for k, v in (headers or [])],
        "url": url,
        "description": desc,
    }
    if body is not None:
        request["header"].append({"key": "Content-Type", "value": "application/json"})
        request["body"] = {
            "mode": "raw",
            "raw": json.dumps(body, indent=2),
            "options": {"raw": {"language": "json"}},
        }
    if auth_none:
        request["auth"] = {"type": "noauth"}

    item: dict = {"name": name, "request": request, "response": []}
    events = []
    if prerequest:
        events.append(
            {
                "listen": "prerequest",
                "script": {"type": "text/javascript", "exec": prerequest.strip().split("\n")},
            }
        )
    if tests:
        events.append(
            {
                "listen": "test",
                "script": {"type": "text/javascript", "exec": tests.strip().split("\n")},
            }
        )
    if events:
        item["event"] = events
    return item


def folder(name: str, desc: str, items: list) -> dict:
    return {"name": name, "description": desc, "item": items}


# --------------------------------------------------------------- the requests

health = folder(
    "00  Is it up",
    "Neither endpoint needs a token, and neither one touches a mainframe. A "
    "host being down is not a reason to restart the gateway, so liveness "
    "never asks it anything.",
    [
        req(
            "GET /health/live",
            "GET",
            "/health/live",
            auth_none=True,
            desc="Is this process running. Nothing else.",
            tests="""
pm.test("200", () => pm.response.to.have.status(200));
pm.test("it says what it is", () => {
  const b = pm.response.json();
  pm.expect(b.status).to.eql("ok");
  pm.expect(b.mode).to.be.oneOf(["standalone", "distributed"]);
});
""",
        ),
        req(
            "GET /health/ready",
            "GET",
            "/health/ready",
            auth_none=True,
            desc=(
                "Can it accept work in its role. Read the `checks` object: it "
                "reports what it is MISSING rather than hiding it. Against the "
                "lab you should see `identity: development tokens (not for "
                "production)` and a non-durable session store. Returns 503 when "
                "no token could be verified at all."
            ),
            tests="""
pm.test("200 or 503, never a lie", () => pm.expect(pm.response.code).to.be.oneOf([200, 503]));
const b = pm.response.json();
pm.test("it names the identity it would use", () => pm.expect(b.checks.identity).to.be.a("string"));
console.log("readiness checks:", JSON.stringify(b.checks, null, 2));
""",
        ),
        req(
            "GET /metrics",
            "GET",
            "/metrics",
            auth_none=True,
            desc=(
                "Prometheus. Deliberately NOT in the OpenAPI document, and "
                "`tests/contract` asserts it is absent from it. Labels carry no "
                "session, user or transaction id: a metrics endpoint is usually "
                "less protected than the API, and those labels would publish "
                "identifiers through it."
            ),
            tests="""
pm.test("200", () => pm.response.to.have.status(200));
pm.test("the gateway's own metrics are there", () =>
  pm.expect(pm.response.text()).to.include("mfg_sessions_active"));
""",
        ),
    ],
)

signin = folder(
    "01  Get a token",
    "`/dev/token` is a DEVELOPMENT endpoint. It is not merely guarded: the "
    "router is NOT MOUNTED when `MFG_DEV_AUTH_ENABLED` is false, so there is "
    "no handler in production that has to remember to refuse, and it is "
    "absent from the published contract. In production you bring your own "
    "OIDC access token and put it in the `accessToken` variable yourself.",
    [
        req(
            "POST /dev/token  (saves accessToken)",
            "POST",
            "/dev/token",
            auth_none=True,
            body={
                "subject": "postman",
                "tenant": "lab",
                "scopes": [
                    "mainframe:session",
                    "mainframe:action",
                    "screen:read",
                    "screen:write",
                    "mainframe:submit",
                    "mainframe:admin",
                ],
                "lifetimeSeconds": 3600,
            },
            desc=(
                "Run this first. The test script stores the token in the "
                "`accessToken` collection variable, and every other request "
                "inherits it as bearer auth.\n\n"
                "The response carries a `warning` field saying what this token "
                "is not. Read it."
            ),
            tests="""
pm.test("200", () => pm.response.to.have.status(200));
const b = pm.response.json();
pm.collectionVariables.set("accessToken", b.accessToken);
pm.test("it admits what it is", () => pm.expect(b.warning).to.include("development"));
console.log("scopes:", b.scopes.join(" "));
""",
        ),
        req(
            "POST /dev/token  — one scope only",
            "POST",
            "/dev/token",
            auth_none=True,
            body={"subject": "postman-reader", "tenant": "lab", "scopes": ["mainframe:session"]},
            desc=(
                "A token with `mainframe:session` and nothing else. Does NOT "
                "overwrite `accessToken`; copy it into the variable by hand to "
                "watch per-action scope checks refuse things. Creating a session "
                "with `captureInitialScreen: true` already needs `screen:read`."
            ),
            tests="""
pm.test("200", () => pm.response.to.have.status(200));
console.log("paste this into accessToken to test scope refusals:", pm.response.json().accessToken);
""",
        ),
    ],
)

capabilities = folder(
    "02  What may this caller reach",
    "Authorization answered before anything is connected to.",
    [
        req(
            "GET /v1/mainframe/capabilities",
            "GET",
            "/v1/mainframe/capabilities",
            desc=(
                "The targets THIS caller's token is allowed to use, the actions "
                "allowed on each, and what this build supports. It requires a "
                "token and always did; the contract now says so.\n\n"
                "`targetId` values from here are what you put in a session "
                "request. By default a caller cannot name a host and port at all."
            ),
            tests="""
pm.test("200", () => pm.response.to.have.status(200));
const b = pm.response.json();
pm.test("at least one approved target", () => pm.expect(b.targets.length).to.be.above(0));
console.log("targets:", b.targets.map(t => t.targetId).join(", "));
""",
        ),
    ],
)

session = folder(
    "03  A session on the mainframe",
    "A session is a live 3270 terminal on a real host. Create it, read it, "
    "close it. Closing it matters: a mainframe has a finite number of "
    "terminals and the lab has seven.",
    [
        req(
            "POST /v1/mainframe/sessions  (saves sessionId)",
            "POST",
            "/v1/mainframe/sessions",
            body={
                "targetId": "{{targetId}}",
                "clientSessionId": "{{clientSessionId}}",
                "terminal": {"deviceType": "{{deviceType}}"},
                "options": {
                    "captureInitialScreen": True,
                    "connectTimeoutMs": 15000,
                    "idleTimeoutSeconds": 600,
                },
            },
            prerequest="""
// A fresh correlation id each run. Re-using one from a previous run would ask
// the gateway to be idempotent about a session that is already closed, which
// is not what this request is demonstrating.
pm.collectionVariables.set("clientSessionId", "postman-" + Date.now());
""",
            desc=(
                "201 with the session, the negotiated terminal and the first "
                "screen.\n\n"
                "Three things worth reading in the response:\n"
                "- `authentication`: `gatewayAuthenticated: true` and "
                "`hostAuthenticated: false`. Being connected is not being signed "
                "on, and these are never collapsed into one flag.\n"
                "- `terminal.tn3270e`: false against Hercules, which negotiates "
                "plain TN3270. You asked for the -E variant and the REQUESTED and "
                "NEGOTIATED types are reported separately.\n"
                "- `sessionId` is server-generated and opaque. It is not your "
                "`clientSessionId`, and it is not an authorization credential.\n\n"
                "`clientSessionId` is your correlation id and makes creation "
                "idempotent: send the same one twice and you get the same session, "
                "not two terminals."
            ),
            tests="""
pm.test("201", () => pm.response.to.have.status(201));
const b = pm.response.json();
pm.collectionVariables.set("sessionId", b.sessionId);
pm.collectionVariables.set("screenVersion", b.screenVersion);
pm.test("READY", () => pm.expect(b.state).to.eql("READY"));
pm.test("connected is not signed on", () => {
  pm.expect(b.authentication.gatewayAuthenticated).to.be.true;
  pm.expect(b.authentication.hostAuthenticated).to.be.false;
});
pm.test("the negotiated device type is reported, not assumed", () =>
  pm.expect(b.terminal.deviceType).to.be.a("string"));
if (b.screen && b.screen.rows) {
  console.log("the screen the host wrote:\\n" + b.screen.rows.map((r, i) => String(i + 1).padStart(3) + " |" + r).join("\\n"));
}
""",
        ),
        req(
            "POST /v1/mainframe/sessions  — same clientSessionId again",
            "POST",
            "/v1/mainframe/sessions",
            body={
                "targetId": "{{targetId}}",
                "clientSessionId": "{{clientSessionId}}",
                "terminal": {"deviceType": "{{deviceType}}"},
            },
            desc=(
                "Idempotent creation. Same `clientSessionId`, same session back "
                "— one terminal, not two. The check and the host connection are "
                "one locked step; a check outside that lock is not a check, and "
                "this used to open two connections under concurrency."
            ),
            tests="""
pm.test("the same session, not a second terminal", () => {
  pm.expect(pm.response.code).to.be.oneOf([200, 201]);
  pm.expect(pm.response.json().sessionId).to.eql(pm.collectionVariables.get("sessionId"));
});
""",
        ),
        req(
            "GET /v1/mainframe/sessions/{sessionId}",
            "GET",
            "/v1/mainframe/sessions/{{sessionId}}",
            desc=(
                "The session as the gateway sees it. If it is `LOST`, "
                "`failureReason` says why — dead worker, expired lease, host "
                "hang-up. Those used to be indistinguishable to the caller who "
                "had to react to them."
            ),
            tests="""
pm.test("200", () => pm.response.to.have.status(200));
const b = pm.response.json();
pm.collectionVariables.set("screenVersion", b.screenVersion);
console.log("state:", b.state, "| screenVersion:", b.screenVersion, "| failureReason:", b.failureReason || "none");
""",
        ),
        req(
            "GET .../screen",
            "GET",
            "/v1/mainframe/sessions/{{sessionId}}/screen",
            desc=(
                "The current screen: rows, geometry, cursor, keyboard state, and "
                "a `fingerprint`. `redactedRegions` counts non-display (password) "
                "fields that were masked — masking happens once, where the screen "
                "is read, so no read path can go round it."
            ),
            tests="""
pm.test("200", () => pm.response.to.have.status(200));
const b = pm.response.json();
pm.collectionVariables.set("screenVersion", b.screenVersion);
pm.test("the geometry the host negotiated", () => {
  pm.expect(b.geometry.rows).to.be.above(0);
  pm.expect(b.geometry.columns).to.be.above(0);
});
console.log(b.rows.map((r, i) => String(i + 1).padStart(3) + " |" + r).join("\\n"));
""",
        ),
        req(
            "GET .../screen?includeFields=true",
            "GET",
            "/v1/mainframe/sessions/{{sessionId}}/screen",
            query=[("includeFields", "true"), ("includeRendering", "false")],
            desc=(
                "Same screen with the field list the host defined: position, "
                "length, and whether each is protected, numeric, intensified or "
                "hidden. `protected: false` is where you may type.\n\n"
                "**A fresh connection to this lab may have no input field at "
                "all.** It lands on either Hercules' welcome screen, which has "
                "none, or VTAM's logon panel, which has exactly one at row 23, "
                "column 12 — both appeared minutes apart on the same lab. "
                "`pressKey Clear` on a fresh session produces the panel, which is "
                "why folder 06 starts with it.\n\n"
                "If this request finds an unprotected field, its test script "
                "points `fieldRow` and `fieldColumn` at it."
            ),
            tests="""
pm.test("200", () => pm.response.to.have.status(200));
const b = pm.response.json();
pm.collectionVariables.set("screenVersion", b.screenVersion);
const open = (b.fields || []).filter(f => !f.protected);
console.log("fields:", (b.fields || []).length, "| unprotected:", open.length);
if (open.length) {
  console.log("first input field:", JSON.stringify(open[0]));
  pm.collectionVariables.set("fieldRow", open[0].row);
  pm.collectionVariables.set("fieldColumn", open[0].column);
}
""",
        ),
    ],
)

cleanup = folder(
    "09  Close it",
    "Last, and not optional. A session is a real terminal on a real host; the "
    "lab has seven of them. An abandoned one is held until the idle sweep "
    "reclaims it.",
    [
        req(
            "DELETE /v1/mainframe/sessions/{sessionId}",
            "DELETE",
            "/v1/mainframe/sessions/{{sessionId}}",
            desc="Closes the session and hands the terminal back.",
            tests="""
pm.test("200", () => pm.response.to.have.status(200));
pm.test("CLOSED", () => pm.expect(pm.response.json().state).to.eql("CLOSED"));
""",
        ),
        req(
            "GET the closed session",
            "GET",
            "/v1/mainframe/sessions/{{sessionId}}",
            desc=(
                "It is still readable after closing, so you can see how it "
                "ended. The record is not deleted out from under you."
            ),
            tests="""
pm.test("200", () => pm.response.to.have.status(200));
console.log("final state:", pm.response.json().state);
""",
        ),
    ],
)


def action(name, params, *, desc, tests="", extra=None, timeout_ms=30000):
    body = {"params": params, "timeoutMs": timeout_ms}
    if extra:
        body.update(extra)
    base_tests = """
pm.test("200", () => pm.response.to.have.status(200));
const b = pm.response.json();
if (b.screenVersion !== undefined) pm.collectionVariables.set("screenVersion", b.screenVersion);
console.log(b.action, "->", b.execution.outcome, "in", b.execution.durationMs + "ms", "| data:", JSON.stringify(b.data));
"""
    return req(
        name,
        "POST",
        "/v1/mainframe/sessions/{{sessionId}}/actions",
        body=body,
        desc=desc,
        tests=base_tests + (tests or ""),
    )


reading = folder(
    "04  Actions that only read",
    "The action name lives in exactly one place — `params.action` — and it is "
    "the discriminator for the parameter union. There is no second copy at "
    "the top level to disagree with it, and an unknown field is refused "
    "rather than ignored.",
    [
        action(
            "readScreen",
            {"action": "readScreen", "includeFields": True},
            desc="The screen as an action, so it lands in the same action log as everything else.",
        ),
        action(
            "getProperties",
            {"action": "getProperties"},
            desc=(
                "What the terminal actually is: negotiated device type, whether "
                "TN3270E was granted, geometry, alternate geometry, code page, and "
                "the terminal library's own version. Against Hercules, `tn3270e` "
                "is false."
            ),
        ),
        action(
            "getFields",
            {"action": "getFields", "editableOnly": True},
            desc="Just the fields you may type into.",
            tests="""
pm.test("fields came back", () => pm.expect(b.data.fields).to.be.an("array"));
""",
        ),
        action(
            "search",
            {"action": "search", "text": "The MVS 3.8j", "mode": "exact", "occurrence": "first"},
            desc=(
                "Screens are fixed-width and a match never spans a row boundary — "
                "that is a property of a 3270 buffer, not a limitation. Modes: "
                "`exact`, `caseInsensitive`, `wildcard`, `regex`.\n\n"
                "This text is on the Hercules welcome screen and on the TK5 logon "
                "panel, so it should be found on either."
            ),
            tests="""
console.log("found:", b.data.found, JSON.stringify(b.data.hit || b.data.hits || {}));
""",
        ),
        action(
            "search — in a region only",
            {
                "action": "search",
                "text": "MVS",
                "mode": "caseInsensitive",
                "region": {"topRow": 1, "leftColumn": 1, "bottomRow": 24, "rightColumn": 80},
            },
            desc="A rectangular region constrains the search. One-based, like every coordinate here.",
        ),
        action(
            "extract — an absolute region",
            {"action": "extract", "region": {"row": 1, "column": 2, "length": 40}},
            desc=(
                "Exactly one of `region`, `toEndOfLine` or `anchor` selects the "
                "source. Mixing them is a validation error rather than a "
                "precedence rule nobody remembers."
            ),
        ),
        action(
            "extract — to the end of a line",
            {"action": "extract", "toEndOfLine": {"row": 1, "column": 2}, "trim": True},
            desc="From a position to the right-hand edge of that row.",
        ),
        action(
            "extract — relative to an anchor",
            {
                "action": "extract",
                "anchor": "MVS 3.8j",
                "anchorOffsetColumns": 0,
                "anchorLength": 20,
                "trim": True,
            },
            desc=(
                "Find text the host wrote, then read a fixed offset from it. On a "
                "real application you anchor on a LABEL and read the value beside "
                "it, with `anchorOffsetColumns` — never on an absolute column that "
                "the next release of the application moves.\n\n"
                "`MVS 3.8j` is used here because it is on both of the two screens a "
                "fresh connection to this lab can get. A 404 `TEXT_NOT_FOUND` means "
                "the anchor is not on the current screen, which is the honest answer "
                "rather than an empty string."
            ),
        ),
    ],
)

writing = folder(
    "06  Actions that type and submit",
    "Typing and submitting are DIFFERENT operations, and this is the one "
    "design decision to understand. `sendText` puts characters in the local "
    "buffer. Nothing reaches the mainframe until an AID key goes down the "
    'wire. A library that parses "[enter]" inside text you typed is a '
    "library that submits a transaction you did not mean to.",
    [
        action(
            "pressKey Clear — the anchor, run this first",
            {"action": "pressKey", "key": "Clear"},
            extra={"expectedScreenVersion": "{{screenVersion}}"},
            desc=(
                "An AID key: this one reaches the host. Run it before the rest of "
                "this folder.\n\n"
                "On this lab Clear is the reliable anchor — from either screen a "
                "fresh connection can get, it produces VTAM's logon panel with one "
                "input field at row 23, column 12, every time. The integration "
                "suite is built on that, and without it `fillField` below has no "
                "field to fill.\n\n"
                "Note the `expectedScreenVersion`. **Every submitting key requires "
                "one**, in every configuration — see the Enter request below."
            ),
            tests="""
pm.test("it was transmitted", () => pm.expect(b.execution.transmitted).to.be.true);
""",
        ),
        action(
            "setCursor",
            {"action": "setCursor", "row": 23, "column": 12},
            desc="One-based, and validated against the negotiated geometry. Row 25 on a 24-row terminal is a 400, not a wrap.",
        ),
        action(
            "sendText",
            {"action": "sendText", "text": "HELLO"},
            desc=(
                "Local only. Nothing has been transmitted. Read the screen after "
                "this and you will see the characters sitting in the field — the "
                "host has not seen them.\n\n"
                "The gateway checks the keyboard lock itself before every input, "
                "because the terminal library does not: typing into a locked "
                "terminal silently edits the local buffer and is never sent."
            ),
        ),
        action(
            "fillField — with a fingerprint check",
            {
                "action": "fillField",
                "row": "{{fieldRow}}",
                "column": "{{fieldColumn}}",
                "value": "HELLO",
                "clearFirst": True,
            },
            desc=(
                "Fills the field containing that position. Run "
                "`GET .../screen?includeFields=true` first: its test script sets "
                "`fieldRow` and `fieldColumn` to the first unprotected field, "
                "which on the TK5 logon panel is row 23, column 12.\n\n"
                "Add `expectedFieldFingerprint` to refuse the write if the field "
                "is not the one you measured. The fingerprint is checked BEFORE "
                "field existence, deliberately."
            ),
        ),
        action(
            "clearField",
            {"action": "clearField", "row": "{{fieldRow}}", "column": "{{fieldColumn}}"},
            desc="Empties the field at that position, locally.",
        ),
        action(
            "pressKey Enter — with expectedScreenVersion",
            {"action": "pressKey", "key": "Enter"},
            extra={"expectedScreenVersion": "{{screenVersion}}", "includeScreen": True},
            desc=(
                "**Every submitting key requires `expectedScreenVersion`, in "
                "every configuration.** Not a setting you can relax: a submitting "
                "key commits whatever is on the screen, so naming the screen you "
                "measured is the only way to know you are committing the one you "
                "believe you are. The policy's `requireExpectedScreenVersionFor` "
                "list only ADDS non-submitting actions to that rule.\n\n"
                'That is the difference between "press Enter" and "press Enter on '
                'the screen I think is there". Two concurrent requests that both '
                "read version 4 used to both transmit; now one wins and the other "
                "is told `SCREEN_VERSION_CONFLICT`.\n\n"
                "`includeScreen: true` returns the screen the host wrote back in "
                "the same response. Note that on this host the reply to input VTAM "
                "cannot interpret is NOT deterministic: an erased screen, "
                "`INPUT NOT RECOGNIZED`, or the panel again. What is reliable is "
                "that anything you typed is gone — only the host can do that."
            ),
            tests="""
if (b.screen) console.log("the host's reply:\\n" + b.screen.rows.map((r, i) => String(i + 1).padStart(3) + " |" + r).join("\\n"));
""",
        ),
        action(
            "pressKey PF3",
            {"action": "pressKey", "key": "PF3"},
            extra={"expectedScreenVersion": "{{screenVersion}}"},
            desc=(
                "The key enumeration is closed and carries NO semantics: nothing "
                'here says PF3 means "back". It means that in CICS and ISPF by '
                "convention, and the gateway does not encode other people's "
                "conventions. Keys: Enter, Clear, Tab, BackTab, Home, NewLine, "
                "EraseEOF, EraseInput, the four cursor keys, Attn, PA1-PA3, "
                "PF1-PF24."
            ),
        ),
    ],
)

waiting = folder(
    "05  Actions that wait",
    'There is no "the screen has been quiet for N milliseconds" predicate '
    "anywhere in this API. Stabilisation by quiet period is the classic 3270 "
    "automation bug — a host that pauses mid-write looks settled — so "
    "readiness here is always a positive assertion about something "
    "observable.\n\n"
    "The three waiting actions make three DIFFERENT claims in "
    "`execution.applicationVerified`, and they are pinned against each other "
    "by a test because two of them once disagreed.\n\n"
    "**This folder runs before the one that submits, on purpose.** These "
    "actions only observe, and the screen a fresh session is on reliably "
    "contains `MVS 3.8j`. After a submit it does not: measured on this host, "
    "Clear from a screen VTAM has been talking to erases it and VTAM may or "
    "may not redraw the panel — so a text predicate run there would be "
    "asserting the host's mood, not the predicate.",
    [
        action(
            "waitForUnlock",
            {"action": "waitForUnlock"},
            desc=(
                "Waits for the keyboard. Measured on a real host: an unlocked "
                "keyboard does NOT mean the next screen has arrived, which is why "
                "`applicationVerified` stays null after a bare keypress instead of "
                "being inferred from a successful transmit."
            ),
        ),
        action(
            "waitForText",
            {"action": "waitForText", "text": "MVS 3.8j", "mode": "caseInsensitive"},
            timeout_ms=10000,
            desc=(
                "Waits for text you named. `applicationVerified: true` when it "
                "held — this returned null until a real-host test caught it "
                "disagreeing with `waitForCondition` over the same kind of "
                "condition."
            ),
            tests="""
pm.test("it claims the verification it performed", () =>
  pm.expect(b.execution.applicationVerified).to.eql(true));
""",
        ),
        action(
            "waitForScreenChange",
            {"action": "waitForScreenChange", "fromScreenVersion": "{{screenVersion}}"},
            timeout_ms=5000,
            desc=(
                "Waits for the host to write ANYTHING. `applicationVerified` is "
                'deliberately null: "the host wrote something" is an observation '
                "about the terminal, not an application state that held.\n\n"
                "Expect this one to TIME OUT if nothing is coming. That is the "
                "correct answer, and it reports `SCREEN_TIMEOUT` rather than a "
                "success."
            ),
            tests="""
console.log("applicationVerified:", b.execution.applicationVerified, "(null here is correct)");
""",
        ),
        action(
            "waitForCondition — all of several",
            {
                "action": "waitForCondition",
                "operator": "all",
                "predicates": [
                    {"kind": "connected"},
                    {"kind": "keyboardUnlocked"},
                    {"kind": "textPresent", "text": "MVS 3.8j", "mode": "caseInsensitive"},
                ],
            },
            timeout_ms=10000,
            desc=(
                "Up to eight predicates, `all` or `any`. Kinds: `connected`, "
                "`keyboardUnlocked`, `screenChanged`, `textPresent`, `textAbsent`, "
                "`screenFingerprint`, `fieldAvailable`.\n\n"
                "`screenFingerprint` is the strong one: you assert the exact screen "
                "you measured is still there."
            ),
            tests="""
pm.test("each predicate is reported, not just the verdict", () =>
  pm.expect(b.data.predicatesSatisfied).to.be.an("array"));
""",
        ),
    ],
)

terminal = folder(
    "08  The terminal itself",
    "Run these last; `disconnect` ends the host connection without closing the session resource.",
    [
        action(
            "resetTerminal",
            {"action": "resetTerminal"},
            desc="Clears the local keyboard-lock state. It does not reset the host.",
        ),
        action(
            "disconnect",
            {"action": "disconnect"},
            desc=(
                "Drops the host connection. The session resource remains, so you "
                "can still read its final state; `DELETE` is what releases it."
            ),
        ),
    ],
)

refusals = folder(
    "07  The refusals, which are the point",
    "This folder is the one to run if you want to know whether the thing is "
    "trustworthy. Every request here SHOULD fail, and the test scripts pass "
    "when it does. The security claims in `SECURITY.md` are all negative "
    "claims, and `tests/security` is 48 tests of exactly this shape.",
    [
        req(
            "No token  → 401",
            "GET",
            "/v1/mainframe/capabilities",
            auth_none=True,
            desc="Every endpoint except liveness and readiness needs a bearer token.",
            tests="""
pm.test("401", () => pm.response.to.have.status(401));
pm.test("and it says which code", () => pm.expect(pm.response.json().code).to.include("UNAUTH"));
""",
        ),
        req(
            "A token the gateway did not issue  → 401",
            "GET",
            "/v1/mainframe/capabilities",
            auth_none=True,
            headers=[("Authorization", "Bearer eyJhbGciOiJub25lIn0.eyJzdWIiOiJhdHRhY2tlciJ9.")],
            desc=(
                "An `alg=none` token, which is the classic one. The algorithm is "
                "checked BEFORE any signature work, and `none` and the HMAC "
                "families cannot even be CONFIGURED — a validator refuses them with "
                "the key-confusion reason, not a comment in a document.\n\n"
                "The JWKS location comes from configuration and never from a claim "
                "in the token."
            ),
            tests="""
pm.test("401", () => pm.response.to.have.status(401));
console.log("code:", pm.response.json().code);
""",
        ),
        req(
            "Basic instead of Bearer  → 401",
            "GET",
            "/v1/mainframe/capabilities",
            auth_none=True,
            headers=[("Authorization", "Basic cG9zdG1hbjpwb3N0bWFu")],
            desc="Only the Bearer scheme is accepted, and the message says so.",
            tests="""
pm.test("401", () => pm.response.to.have.status(401));
pm.test("it names the scheme", () => pm.expect(pm.response.json().message).to.include("Bearer"));
""",
        ),
        req(
            "A target that is not in the policy  → 403",
            "POST",
            "/v1/mainframe/sessions",
            body={"targetId": "production-payments", "terminal": {"deviceType": "IBM-3278-2"}},
            desc=(
                "Deny by default. A caller names a `targetId` from an approved "
                "policy document, and anything else is refused before a socket is "
                "opened."
            ),
            tests="""
pm.test("403 or 404, never a connection", () => pm.expect(pm.response.code).to.be.oneOf([403, 404]));
console.log("code:", pm.response.json().code, "|", pm.response.json().message);
""",
        ),
        req(
            "Naming your own host and port  → refused",
            "POST",
            "/v1/mainframe/sessions",
            body={
                "target": {"host": "169.254.169.254", "port": 80, "tls": "plaintext"},
                "terminal": {"deviceType": "IBM-3278-2"},
            },
            desc=(
                "The raw target descriptor is off by default and a production "
                "configuration refuses to START with it on. The address here is the "
                "cloud metadata endpoint, which is blocked in EVERY mode with no "
                "override — along with link-local and multicast ranges.\n\n"
                "This is the SSRF question, and the answer is that a caller-supplied "
                "host is untrusted input."
            ),
            tests="""
pm.test("refused", () => pm.expect(pm.response.code).to.be.oneOf([400, 403, 422]));
console.log("code:", pm.response.json().code, "|", pm.response.json().message);
""",
        ),
        req(
            "A session that is not yours  → 404, not 403",
            "GET",
            "/v1/mainframe/sessions/ses_someoneelsessessionidentifier",
            desc=(
                '"It does not exist" and "it is not yours" are deliberately '
                "indistinguishable. Telling a caller that a session id is real but "
                "belongs to another tenant is itself information."
            ),
            tests="""
pm.test("404", () => pm.response.to.have.status(404));
""",
        ),
        req(
            "Enter with no expectedScreenVersion  → 409",
            "POST",
            "/v1/mainframe/sessions/{{sessionId}}/actions",
            body={"params": {"action": "pressKey", "key": "Enter"}, "timeoutMs": 30000},
            desc=(
                "Unconditional for a submitting key, in every configuration. The "
                "refusal is the feature: the caller has to prove which screen it "
                "measured before it may commit it."
            ),
            tests="""
pm.test("409", () => pm.response.to.have.status(409));
console.log("code:", pm.response.json().code);
""",
        ),
        req(
            "A stale expectedScreenVersion  → 409",
            "POST",
            "/v1/mainframe/sessions/{{sessionId}}/actions",
            body={
                "params": {"action": "pressKey", "key": "Enter"},
                "timeoutMs": 30000,
                "expectedScreenVersion": 1,
            },
            desc=(
                "Version 1 is the screen the session was created on. Once anything "
                "has moved, this is a conflict — re-read the screen and decide. Do "
                "not retry blindly; the screen under you changed for a reason."
            ),
            tests="""
pm.test("409 once the screen has moved", () => pm.expect(pm.response.code).to.be.oneOf([409, 200]));
if (pm.response.code === 409) console.log("code:", pm.response.json().code);
else console.log("version 1 was still current; press Clear and run this again");
""",
        ),
        req(
            "An extra field at the top level  → 400",
            "POST",
            "/v1/mainframe/sessions/{{sessionId}}/actions",
            body={
                "action": "pressKey",
                "key": "Clear",
                "params": {"action": "pressKey", "key": "Clear"},
            },
            desc=(
                "`action` and `key` belong in `params` and nowhere else. A second "
                "copy at the top level could disagree with it, so the model forbids "
                "extra fields and the caller is TOLD rather than having them "
                "silently ignored. This is a real mistake that a permissive model "
                "would have hidden."
            ),
            tests="""
pm.test("400 or 422", () => pm.expect(pm.response.code).to.be.oneOf([400, 422]));
console.log(pm.response.json().detail || pm.response.json().message);
""",
        ),
        req(
            "A coordinate off the screen  → 400",
            "POST",
            "/v1/mainframe/sessions/{{sessionId}}/actions",
            body={"params": {"action": "setCursor", "row": 99, "column": 1}, "timeoutMs": 30000},
            desc=(
                "Coordinates are one-based and validated against the geometry the "
                "host actually negotiated — not against a constant. Row 99 on a "
                "24-row terminal does not wrap."
            ),
            tests="""
pm.test("refused", () => pm.expect(pm.response.code).to.be.oneOf([400, 422]));
""",
        ),
    ],
)

collection = {
    "info": {
        "name": "Mainframe Terminal Automation Platform",
        "_postman_id": "6d1f0a2e-0b7a-4f3d-9c21-7a1f5e3c8d40",
        "description": (
            "# Mainframe Terminal Automation Platform\n\n"
            "A TN3270/TN3270E gateway: a 3270 terminal session as an "
            "authenticated, authorized REST resource.\n\n"
            "Generated from `docs/api/openapi.json` and **run against a real "
            "MVS 3.8J host under Hercules** before it was committed. Every "
            "request body here was accepted by the server, and every request "
            "in folder 08 was refused by it.\n\n"
            "## Run it in this order\n\n"
            "1. **00 Is it up** — no token needed.\n"
            "2. **01 Get a token** — the first request stores `accessToken` for "
            "everything else.\n"
            "3. **02 What may this caller reach** — the approved destinations.\n"
            "4. **03 A session** — the first request stores `sessionId`.\n"
            "5. **04 - 06** — the actions: reading, then waiting, then the "
            "ones that type and submit. That order is deliberate.\n"
            "6. **07 The refusals** — every one of these should fail, and the "
            "tests pass when it does.\n"
            "7. **08 - 09** — disconnect, then close.\n\n"
            "**Run collection** works top to bottom: the folders are in "
            "dependency order, and the close is last on purpose.\n\n"
            "## What you need running\n\n"
            "The gateway, and a mainframe for it to reach:\n\n"
            "```\n"
            "export MFG_LAB_HERCULES_IMAGE='praths/mvs-tk5@sha256:acd4520773523da72705b7d0d32091dd1fa2b525198b792e42c530d2fffc97a8'\n"
            "make lab-up\n"
            "make run\n"
            "```\n\n"
            "`make run` serves on 8080. **`baseUrl` in this collection is 8090**, "
            "because 8080 was already taken on the machine this was built on — "
            "change the variable, or run with `MFG_PORT=8090`.\n\n"
            "Without a mainframe the gateway still starts and `00`, `01`, `02` "
            "and most of `07` still work; session creation will report "
            "`CONNECT_TIMEOUT`, which is the truth and not a fixture.\n\n"
            "## Two things this API will not do for you\n\n"
            "**Typing is not submitting.** `sendText` writes to the local 3270 "
            "buffer. Nothing reaches the mainframe until an AID key — Enter, "
            "Clear, a PF key — goes down the wire.\n\n"
            "**An unknown outcome is a real answer.** If an AID was transmitted "
            "and the reply was never observed, you get `UNKNOWN`, with "
            "`ambiguous: true`. The gateway will not retry it, not even under an "
            'idempotency key, because "we did not see a reply" is not evidence '
            "that the host did not act. Anything you build on this needs "
            "somewhere for that to go."
        ),
        "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
    },
    "auth": {
        "type": "bearer",
        "bearer": [{"key": "token", "value": "{{accessToken}}", "type": "string"}],
    },
    "event": [
        {
            "listen": "test",
            "script": {
                "type": "text/javascript",
                "exec": [
                    "// Runs after every request in the collection.",
                    "// Keeps sessionId and screenVersion current, so the requests",
                    "// can be run in any order without hand-copying ids.",
                    "try {",
                    "  const b = pm.response.json();",
                    "  if (b && typeof b === 'object') {",
                    "    if (b.sessionId && pm.response.code < 400) pm.collectionVariables.set('sessionId', b.sessionId);",
                    "    if (b.screenVersion !== undefined && pm.response.code < 400) pm.collectionVariables.set('screenVersion', b.screenVersion);",
                    "  }",
                    "} catch (e) { /* not JSON: /metrics, for one */ }",
                    "",
                    "// Every error response carries a correlationId. Log it: it is",
                    "// what ties this reply to the gateway's own audit record.",
                    "if (pm.response.code >= 400) {",
                    "  try { console.log('correlationId:', pm.response.json().correlationId); } catch (e) {}",
                    "}",
                ],
            },
        }
    ],
    "variable": [
        {
            "key": "baseUrl",
            "value": BASE_URL,
            "type": "string",
            "description": "The project default is 8080; this is 8090 because 8080 was taken.",
        },
        {
            "key": "accessToken",
            "value": "",
            "type": "string",
            "description": "Set by '01 Get a token'. In production, paste your own OIDC access token here.",
        },
        {
            "key": "sessionId",
            "value": "",
            "type": "string",
            "description": "Set by session create.",
        },
        {
            "key": "screenVersion",
            "value": "1",
            "type": "string",
            "description": "Kept current by the collection's test script. Optimistic concurrency, not a counter to admire.",
        },
        {
            "key": "targetId",
            "value": "lab-mvs",
            "type": "string",
            "description": "From GET /capabilities. 'lab-protocol-fixture' is the fixture, which is NOT a mainframe.",
        },
        {
            "key": "deviceType",
            "value": "IBM-3278-2-E",
            "type": "string",
            "description": "Requested. Hercules negotiates plain TN3270, so tn3270e comes back false — which is reported, not hidden.",
        },
        {"key": "clientSessionId", "value": "postman-walkthrough-1", "type": "string"},
        {"key": "fieldRow", "value": "23", "type": "string"},
        {"key": "fieldColumn", "value": "12", "type": "string"},
    ],
    "item": [
        health,
        signin,
        capabilities,
        session,
        reading,
        waiting,
        writing,
        refusals,
        terminal,
        cleanup,
    ],
}

environment = {
    "id": "4f2b9c1d-8e3a-4a6b-9f0c-2d7e5b1a3c84",
    "name": "Mainframe gateway — local lab",
    "values": [
        {"key": "baseUrl", "value": BASE_URL, "enabled": True},
        {"key": "targetId", "value": "lab-mvs", "enabled": True},
        {"key": "deviceType", "value": "IBM-3278-2-E", "enabled": True},
        {"key": "accessToken", "value": "", "enabled": True},
        {"key": "sessionId", "value": "", "enabled": True},
        {"key": "screenVersion", "value": "1", "enabled": True},
        {"key": "clientSessionId", "value": "postman-walkthrough-1", "enabled": True},
        {"key": "fieldRow", "value": "23", "enabled": True},
        {"key": "fieldColumn", "value": "12", "enabled": True},
    ],
    "_postman_variable_scope": "environment",
}

OUT.mkdir(parents=True, exist_ok=True)
(OUT / "mainframe-gateway.postman_collection.json").write_text(
    json.dumps(collection, indent=2) + "\n"
)
(OUT / "mainframe-gateway-lab.postman_environment.json").write_text(
    json.dumps(environment, indent=2) + "\n"
)

# --- the check that matters: every path and method is one the contract has.
methods = {
    (path, method.upper())
    for path, ops in SPEC["paths"].items()
    for method in ops
    if method in ("get", "post", "delete")
}


def walk(items):
    for it in items:
        if "item" in it:
            yield from walk(it["item"])
        else:
            yield it


unknown = []
count = 0
for item in walk(collection["item"]):
    count += 1
    raw = item["request"]["url"]["raw"].split("?")[0].replace("{{baseUrl}}", "")
    method = item["request"]["method"]
    # Normalise the path variables back to their contract spelling.
    normalised = raw
    for var in ("{{sessionId}}", "ses_someoneelsessessionidentifier"):
        normalised = normalised.replace(var, "{sessionId}")
    if normalised in ("/metrics", "/dev/token"):
        continue  # deliberately outside the published contract
    if (normalised, method) not in methods:
        unknown.append(f"{method} {normalised}")

if unknown:
    raise SystemExit(
        "these requests name endpoints the contract does not have: " + ", ".join(unknown)
    )

print(f"wrote {OUT}/ -- {count} requests in {len(collection['item'])} folders")
