"""Fire every request in examples/postman/ at a running gateway.

    make run                      # in one shell
    make postman-check            # in another

A published collection whose bodies the server rejects is worse than none, and
"it was generated from the spec" does not establish that a body is accepted --
the spec cannot say that `pressKey:Enter` needs an `expectedScreenVersion`, or
that `fillField` needs a screen with a field on it. Both were found by sending
these requests.

This is not newman: it does what Postman does to the requests themselves --
resolve `{{variables}}`, apply the collection's bearer auth unless the request
overrides it, send the body as written, and carry `sessionId`,
`screenVersion`, `fieldRow` and `fieldColumn` forward the way the collection's
test scripts do. It therefore verifies the REQUESTS, and not the JavaScript in
them, which only Postman runs. Install newman and point it at the same file if
you want those executed too.

Exit status is 1 only when a request could not be SENT. A 4xx is not a failure
here: ten of these requests are refusals, and the refusals are the point.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parent.parent.parent
COLLECTION = REPO / "examples" / "postman" / "mainframe-gateway.postman_collection.json"
collection = json.loads(COLLECTION.read_text())

variables: dict[str, str] = {v["key"]: str(v["value"]) for v in collection["variable"]}

#: The collection ships the gateway's default port. A machine with something
#: else on 8080 passes another one rather than editing the collection.
if len(sys.argv) > 1:
    variables["baseUrl"] = sys.argv[1].rstrip("/")

#: The collection's create request has a pre-request script that does this.
#: Postman runs it; this does not run JavaScript, so it does the same thing
#: here -- and it matters more than it looks. A clientSessionId left over from
#: a previous run whose create never completed makes every later create with
#: that id block on the same per-correlation-id lock, with no timeout.
variables["clientSessionId"] = f"postman-check-{int(time.time() * 1000)}"
print(f"{COLLECTION.name} -> {variables['baseUrl']}\n")


def resolve(text: str) -> str:
    def one(m: re.Match[str]) -> str:
        return variables.get(m.group(1), m.group(0))

    return re.sub(r"\{\{(\w+)\}\}", one, text)


def resolve_json(raw: str) -> object:
    """Resolve variables inside a JSON body, keeping integers integral.

    A {{screenVersion}} in an integer position must not become a string: the
    server would reject it, and Postman does not do that either.
    """
    resolved = resolve(raw)
    try:
        return json.loads(resolved)
    except json.JSONDecodeError:
        # A quoted variable that stood in for a number.
        fixed = re.sub(r'"(\d+)"', r"\1", resolved)
        return json.loads(fixed)


def coerce_numbers(value: object) -> object:
    """Numeric-looking strings that came from variables become numbers."""
    if isinstance(value, dict):
        return {k: coerce_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [coerce_numbers(v) for v in value]
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return value


NUMERIC_KEYS = {"row", "column", "length", "expectedScreenVersion", "fromScreenVersion"}


def fix_numeric(value: object) -> object:
    if isinstance(value, dict):
        return {
            k: (
                int(v)
                if k in NUMERIC_KEYS and isinstance(v, str) and v.isdigit()
                else fix_numeric(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [fix_numeric(v) for v in value]
    return value


def walk(items: list, trail: str = "") -> object:
    for item in items:
        if "item" in item:
            yield from walk(item["item"], item["name"])
        else:
            yield trail, item


results: list[tuple[str, str, str, int, str]] = []
client = httpx.Client(timeout=60.0)

for folder_name, item in walk(collection["item"]):
    request = item["request"]
    url = resolve(request["url"]["raw"])
    method = request["method"]

    headers = {h["key"]: resolve(h["value"]) for h in request.get("header", [])}
    override = request.get("auth", {}).get("type") == "noauth"
    if not override and "Authorization" not in headers:
        headers["Authorization"] = f"Bearer {variables.get('accessToken', '')}"

    body = None
    if "body" in request:
        body = fix_numeric(resolve_json(request["body"]["raw"]))

    try:
        response = client.request(method, url, headers=headers, json=body)
    except Exception as exc:
        results.append((folder_name, item["name"], method, -1, f"{type(exc).__name__}: {exc}"))
        continue

    note = ""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            if payload.get("accessToken") and "one scope" not in item["name"]:
                variables["accessToken"] = payload["accessToken"]
            if payload.get("sessionId") and response.status_code < 400:
                variables["sessionId"] = payload["sessionId"]
            if payload.get("screenVersion") is not None and response.status_code < 400:
                variables["screenVersion"] = str(payload["screenVersion"])
            if payload.get("code"):
                note = payload["code"]
            elif payload.get("detail") and response.status_code >= 400:
                note = str(payload["detail"])[:70]
            elif isinstance(payload.get("fields"), list):
                open_fields = [f for f in payload["fields"] if not f.get("protected")]
                if open_fields:
                    variables["fieldRow"] = str(open_fields[0]["row"])
                    variables["fieldColumn"] = str(open_fields[0]["column"])
                note = f"{len(payload['fields'])} fields, {len(open_fields)} open"
            elif payload.get("execution"):
                note = f"{payload['execution']['outcome']} {payload['execution']['durationMs']}ms"
            elif payload.get("state"):
                note = payload["state"]
    except Exception:
        note = "non-JSON"

    results.append((folder_name, item["name"], method, response.status_code, note))

client.close()

folder = None
for f, name, method, code, note in results:
    if f != folder:
        print(f"\n{f}")
        folder = f
    flag = " " if 200 <= code < 300 else ("!" if code < 0 else "·")
    print(f" {flag} {code:>4}  {method:<6} {name[:58]:<58} {note}")

failed = [r for r in results if r[3] < 0]
print(f"\n{len(results)} requests sent, {len(failed)} could not be sent")
sys.exit(1 if failed else 0)
