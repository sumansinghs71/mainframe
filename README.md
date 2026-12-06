# Mainframe Terminal Automation Platform

A vendor-neutral TN3270/TN3270E gateway. It turns a 3270 terminal session into
an authenticated, authorized REST resource: create a session against an
*explicitly approved* destination, execute typed actions on the screen, read
what the host wrote, close the session.

If you have never touched a mainframe, start with
[What a 3270 terminal actually is](#what-a-3270-terminal-actually-is).

**Status: not production ready, and this README says exactly why.** Every
claim below is written at one of four levels, and the distinction is the
point:

| Claim | Means |
|---|---|
| **written** | the code exists |
| **builds** | it imports, starts, and the contract it publishes is the one it serves |
| **tested** | automated tests exercised it against a real socket or a real process |
| **verified** | it ran against a real host operating system over TN3270 |

The terminal path reached **verified** on 2026-12-06, against MVS 3.8J running
under Hercules: see [Integration testing](#integration-testing-against-a-real-host).
Much of the rest has not, and the table below says which is which.
`make verify` writes that judgement to `verification-report.json` in a form a
CI job can read, and it will not report a stage that did not run as a pass.

---

## What works, and how well

Taken from `verification-report.json`, written by `make verify` on this
machine:

```
passed=12 failed=0 notExecuted=0
  gate phase1_foundation: MET
  gate phase2_real_terminal_execution: MET
  gate phase3_security: MET
  gate phase4_reliability_and_state: MET
  gate transport_security_to_the_host: MET
highest claim supported: verified
```

That run had the Hercules lab up. Without it the `integration` and `host_tls`
stages report `not_executed`, two gates go back to NOT MET, and the highest
supported claim drops to `tested` — which is what a clone of this repository
will see, because it ships no mainframe image.

| Area | Level | Evidence |
|---|---|---|
| REST API, session lifecycle, action engine | **tested** | `tests/api`, `tests/contract` — 40 tests through a real worker process and a real socket |
| TN3270E negotiation, 3270 datastream, field attributes | **tested** | `tests/protocol` — 31 tests against `lab/protocol-server`, including a table proving the fixture's own 3270 constants against the library's |
| Token verification, SSRF, DNS rebinding, destination policy | **tested** | `tests/security` — 48 tests, all negative cases, six of them starting the real process and reading its exit code |
| Killed workers, expired leases, fencing, unknown outcomes | **tested** | `tests/resilience` — 12 tests that `SIGKILL` real processes |
| Serial execution per session, independent sessions | **tested** | `tests/concurrency` — 7 tests, including two concurrent `Enter`s against one screen |
| A real host operating system | **verified** | `tests/integration` — 21 tests against MVS 3.8J on Hercules, run five times. `docs/testing/VERIFICATION.md` |
| An application logon (TSO), TN3270E or a password field **on a host** | **not executed** | the suite takes no credentials; this host offers no TN3270E and no screen it reaches has a non-display field |
| TLS to a host | **tested** | `tests/integration/test_host_tls.py` — 7 tests: a real handshake against a real chain, then TN3270 to MVS behind it, and a refusal for each way a certificate can be wrong. The TLS peer is a proxy, so **no mainframe speaking TLS has been reached** |
| Container image and Compose stack | **tested** | built, started, and used to drive the real mainframe from inside a container. `deploy/` |
| CI | **written** | `.github/workflows/verify.yml`; no run on a GitHub runner yet |
| Helm chart | **not started** | deliberately: nothing here has a Kubernetes cluster to test one against |
| Mode B (PostgreSQL, distributed ownership) | **written** | modelled in the lifecycle and the registry; no store implementation |
| Python and Java SDKs, MCP integration | **not started** | |

---

## Quick start

Needs Python 3.12+ and [uv](https://docs.astral.sh/uv/). Docker only for the
Hercules lab, which is optional and which you must supply an image for.

```bash
git clone https://github.com/sumansinghs71/mainframe.git
```

```bash
cd mainframe
```

```bash
make install
```

```bash
make lab-up
```

`make lab-up` is the one that will stop you. It does not download a mainframe
and it does not substitute anything for one — it prints what it needs and
exits 3. Read [lab/hercules/README.md](lab/hercules/README.md), then either
supply an image or skip it: everything below works without one.

```bash
make lab-smoke
```

That is the end-to-end walkthrough. With no mainframe answering on port 3270
it starts the protocol fixture instead and *says so*:

```
no TN3270 host on 127.0.0.1:3270; starting the protocol fixture on 3271
OK 127.0.0.1:3271 is negotiating telnet: DO TN3270E  [TN3270E offered]

running the walkthrough against: the protocol fixture (NOT a mainframe)
```

It ends with the same distinction:

```
====================================================================
SMOKE PASSED
Target: lab-protocol-fixture. What this proves depends on what that target is:
  lab-protocol-fixture -> the API, policy, worker and adapter over a real
    socket and a real 3270 datastream. NOT integration evidence.
  lab-mvs              -> a real host operating system. Integration evidence.
```

```bash
make test
```

```bash
make test-integration
```

```bash
make lab-down
```

Every one of those targets is implemented. `make help` lists the rest.

---

## Postman

```bash
make postman
```

`examples/postman/` holds a collection of 44 requests in 10 folders and an
environment for the local lab. Import both, run **01 Get a token**, then
**Run collection**. Folder 07 is the one to look at: ten requests that should
all fail, with the test scripts passing when they do.

It is generated from `docs/api/openapi.json`, and every request in it was sent
to a real MVS 3.8J host before it was committed — twice, to be sure it is
repeatable:

```bash
make postman-check BASE_URL=http://127.0.0.1:8080
```

44 sent, 0 unsendable, 34 successes and 10 refusals each carrying the error
code it is supposed to carry. `examples/postman/README.md` explains why the
folders are in the order they are; both reasons were found by running it
against the host.

---

## The REST walkthrough, by hand

All output below is copied from an actual run on this machine. Nothing here is
illustrative.

Start the fixture and the gateway in one terminal:

```bash
make fixture-up && make run
```

### 1. Is it up?

```bash
curl -s localhost:8080/health/live | jq
```

```json
{
  "status": "ok",
  "mode": "standalone",
  "role": "api+worker",
  "checks": {
    "process": "ok"
  },
  "version": "0.1.0"
}
```

Liveness contacts no mainframe, on purpose: one unreachable host must not make
a healthy gateway look dead. Readiness is the one that reports dependencies,
and it does not hide what this mode cannot do:

```bash
curl -s localhost:8080/health/ready | jq .checks
```

```json
{
  "identity": "development tokens (not for production)",
  "destinationPolicy": "2 approved target(s), policy version lab-v1",
  "workers": "0 running",
  "sessionStore": "in-memory, not durable: a restart loses every session"
}
```

### 2. Get a token

In production this comes from your own OIDC provider and the gateway verifies
it as a resource server. In the lab there is a development issuer, which
**production configuration refuses to start with**:

```bash
TOKEN=$(curl -s localhost:8080/dev/token \
  -H 'content-type: application/json' \
  -d '{"subject":"dev-user","tenant":"lab","scopes":["mainframe:session","mainframe:action","screen:read","screen:write","mainframe:submit"]}' \
  | jq -r .accessToken)
```

Without one, nothing is reachable:

```json
{
  "code": "UNAUTHENTICATED",
  "message": "an Authorization: Bearer token is required",
  "correlationId": "b93b11f537c24c29a7d4cbe1144dd12b",
  "retrySafe": false,
  "ambiguous": false
}
```

### 3. What may this caller reach?

```bash
curl -s localhost:8080/v1/mainframe/capabilities -H "authorization: Bearer $TOKEN" | jq '.terminalLibrary, .targets[0]'
```

```json
{
  "name": "tnz",
  "version": "0.6.8",
  "adapter": "tnz"
}
{
  "targetId": "lab-mvs",
  "environment": "lab",
  "tls": "plaintext",
  "deviceTypes": [
    "IBM-3278-2",
    "IBM-3278-2-E",
    "IBM-3279-2-E"
  ],
  "maxSessions": 4,
  "permittedActions": ["*"]
}
```

`targets` lists only destinations **this** caller is authorized for, and never
their hostnames. Knowing a hostname authorizes nothing here.

### 4. Create a session

```bash
SESSION=$(curl -s localhost:8080/v1/mainframe/sessions \
  -H "authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"targetId":"lab-protocol-fixture","clientSessionId":"smoke-1","terminal":{"deviceType":"IBM-3278-2-E"}}' \
  | tee /dev/stderr | jq -r .sessionId)
```

```json
{
  "sessionId": "ses_pat7XLBu7R4HcU0t7enm_4kn8y6BZrk1j3IyD9MSdZ8",
  "clientSessionId": "smoke-1",
  "state": "READY",
  "targetId": "lab-protocol-fixture",
  "environment": "lab",
  "authentication": {
    "gatewayAuthenticated": true,
    "gatewayPrincipal": "dev-user",
    "gatewayTenant": "lab",
    "hostAuthenticated": false
  },
  "terminal": {
    "deviceType": "IBM-3278-2-E",
    "requestedDeviceType": "IBM-3278-2-E",
    "tn3270e": true,
    "geometry": { "rows": 24, "columns": 80 },
    "alternateGeometry": { "rows": 24, "columns": 80 },
    "codePage": "cp037",
    "secure": false,
    "certificateVerified": false,
    "hostnameVerified": false
  },
  "screenVersion": 1,
  "policyVersion": "lab-v1"
}
```

Three things in that response are deliberate:

- **`sessionId` is not `clientSessionId`.** The id you get back is generated
  by the server and opaque. Your own correlation id makes creation idempotent
  and is never the authoritative id.
- **`gatewayAuthenticated` and `hostAuthenticated` are separate.** You proved
  who you are to the gateway. Nobody is signed on to any host application. A
  connected socket is not a logon.
- **`deviceType` and `requestedDeviceType` are separate.** The first is what
  was negotiated. Asking is not getting.

### 5. Read the screen

```bash
curl -s "localhost:8080/v1/mainframe/sessions/$SESSION/screen?includeFields=true" \
  -H "authorization: Bearer $TOKEN" | jq -r '.rows[]' | cat -n | sed -n '1,10p'
```

```
     1 |  FIXTURE TERMINAL SERVICE                                  SCREEN ONE
     3 |  ENTER A VALUE AND PRESS ENTER
     5 |  VALUE                                 <
     7 |  SECRET                                <
     9 |  COUNT                                 <
    22 |  PF3=EXIT TO SCREEN ONE  PF8=SCREEN THREE
    24 |  READY
```

The fields come back with what the host said about them, not what the gateway
guessed:

```json
{
  "row": 7, "column": 20, "length": 19,
  "protected": false, "numeric": false, "intensified": false,
  "hidden": true, "modified": false, "detectable": false,
  "attributeByte": 76
}
```

`hidden: true` is a 3270 non-display field — a password field. Its contents
are masked inside the worker before any snapshot exists, so there is no
response, log line or cached object that holds them. `redactedRegions` counts
how many were masked without saying what was in them.

### 6. Type, then submit. They are different operations.

```bash
curl -s localhost:8080/v1/mainframe/sessions/$SESSION/actions \
  -H "authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"params":{"action":"sendText","text":"[Enter]"}}' | jq .execution
```

```json
{
  "outcome": "SUCCEEDED",
  "transportConnected": true,
  "terminalReady": true,
  "transmitted": false,
  "durationMs": 0
}
```

`transmitted: false`. The literal text `[Enter]` was typed into a field as
seven characters. **No string you can put in `sendText` becomes a keypress.**
That is why the adapter is built on the terminal library's low-level object
rather than its scripting layer, where `[enter]` in a string *is* a
transmitted Enter.

To actually submit, name a key from the closed enumeration — and say which
screen you measured:

```bash
VERSION=$(curl -s localhost:8080/v1/mainframe/sessions/$SESSION/screen \
  -H "authorization: Bearer $TOKEN" | jq .screenVersion)
```

```bash
curl -s localhost:8080/v1/mainframe/sessions/$SESSION/actions \
  -H "authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d "{\"params\":{\"action\":\"pressKey\",\"key\":\"Enter\"},\"timeoutMs\":10000,\"expectedScreenVersion\":$VERSION}" | jq .execution
```

```json
{
  "outcome": "SUCCEEDED",
  "transportConnected": true,
  "terminalReady": true,
  "transmitted": true,
  "durationMs": 1
}
```

And the host wrote:

```
     1 |  FIXTURE TERMINAL SERVICE                                  SCREEN TWO
     3 |  KEY Enter
     5 |  ECHO SMOKE42
     7 |  TRANSACTION ACCEPTED
    22 |  PF3=EXIT TO SCREEN ONE
    24 |  READY
```

Note what the gateway does **not** claim. `applicationVerified` is absent: no
application-level condition was evaluated, so the gateway will not infer from
a successful transmit that a business operation happened. "TRANSACTION
ACCEPTED" is text on a screen; if you need that to be a fact, ask for it with
`waitForCondition`, and then `applicationVerified` is `true` because something
actually checked.

Submit against the version you already used and it is refused:

```json
{
  "code": "SCREEN_VERSION_CONFLICT",
  "message": "screen has moved from version 3 to 4; re-read before acting",
  "retrySafe": false,
  "ambiguous": false
}
```

### 7. Coordinates are one-based, and validated

```bash
curl -s localhost:8080/v1/mainframe/sessions/$SESSION/actions \
  -H "authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"params":{"action":"extract","region":{"row":999,"column":1,"length":4}}}' | jq
```

```json
{
  "code": "INVALID_COORDINATES",
  "message": "position row=999 column=1 is outside the negotiated 24x80 screen",
  "retrySafe": false,
  "ambiguous": false
}
```

A typed 400, not a 200 carrying a failure. The action never ran, so the
gateway has not observed whether the transport was connected or the terminal
ready, and it will not report values it did not measure.

### 8. Another tenant

```json
{
  "code": "SESSION_NOT_FOUND",
  "message": "no session ses_jPBgTTB0Gn-53NAf1GmCAE0IisHKRFwYXTA9Pv0Hmuk"
}
```

404, not 403. A session id is not an authorization credential and its
existence is not confirmed to someone who may not use it.

### 9. Close

```bash
curl -s -X DELETE localhost:8080/v1/mainframe/sessions/$SESSION \
  -H "authorization: Bearer $TOKEN" | jq .state
```

```json
"CLOSED"
```

---

## What a 3270 terminal actually is

A mainframe application does not expose functions. It paints an 80×24
character screen and waits. A screen is divided into *fields*, each marked
protected (you cannot type there), numeric, intensified or **non-display** (a
password field). You move the cursor, type into unprotected fields, and then
press an **AID key** — Enter, Clear, PF1–PF24 — which transmits the modified
fields to the host as one unit. While the host is thinking, the keyboard is
*locked*; when it has finished writing the new screen it unlocks it.

Four consequences shape this entire gateway:

1. **Typing and submitting are different acts.** Typing changes a local
   buffer. An AID key is a transaction.
2. **There is no response object.** You get a new screen, or you get nothing.
   Deciding whether the host is finished means watching observables — the
   keyboard lock, the buffer, a string you expect — not waiting for a reply.
3. **An AID key may be irreversible.** If you transmit one and then cannot
   observe what followed, you do not know whether the host acted. The gateway
   calls that `UNKNOWN_OUTCOME`, reports it as neither success nor failure,
   and never retries it for you.
4. **One terminal, one cursor.** Two concurrent writes to a session do not
   merge; they produce a screen nobody asked for. Mutating actions on a
   session are therefore strictly serial.

---

## Architecture

```
client ──HTTP──▶ API (FastAPI, OpenAPI 3.1)
                  │  authenticate: OIDC resource server, local JWKS
                  │  authorize:    deny-by-default destination + action policy
                  │  session:      lifecycle, quotas, ownership leases, fencing
                  ▼
              one supervised worker process per session
                  │  NDJSON framed protocol over pipes, size-limited
                  │  non-root, rlimits, private empty working directory
                  ▼
              terminal adapter (tnz 0.6.8, pinned)
                  │
                  ▼
              TN3270/TN3270E ──▶ host
```

- **One session has exactly one owning worker process.** A worker never
  executes another session's actions; it refuses a request whose session id is
  not its own.
- **A dead worker means the session is `LOST`.** There is no transparent
  reconnection and no attempt to migrate a live terminal object into a
  database. A new session is required, and the response says so.
- **Every request is authorized before it touches session state**, on every
  action, not once at creation.
- **The adapter is the only code that knows the terminal library exists.** It
  was written against the installed package's source, not against assumptions
  about it; the findings that shaped it are in `CLAUDE.md`.

### Two modes

| | Mode A (standalone) | Mode B (distributed) |
|---|---|---|
| Instances | one | many API replicas |
| Session metadata | in-memory | PostgreSQL |
| Durability | **none** — a restart loses every session | metadata survives; terminal connections do not |
| Status | **tested** | **written** |

Mode A is honest about what it is: `/health/ready` reports
`"in-memory, not durable: a restart loses every session"`. Serialization in
Mode A is a process-local lock; Mode B needs the same guarantees in the store
(a unique constraint on the correlation id, a compare-and-set on the screen
version) and that is not implemented.

---

## Security

Implemented and tested (`tests/security`, 48 negative cases):

- **A genuine OIDC resource server.** Signature, algorithm allowlist checked
  *before* any signature work, exact issuer, audience, expiry, token type,
  scopes, tenant. The JWKS location comes from configuration and **never** from
  a token claim. `alg=none` and the HMAC families cannot be configured at all:
  the validator refuses them with the key-confusion reason.
- **Deny-by-default destinations.** A target is approved by id, and every
  restriction on it is required — an omitted field is a configuration error,
  not an absence of restriction. Hostname *and* resolved address are both
  checked, and the address is re-checked after resolution, which is what makes
  DNS rebinding fail. Cloud metadata endpoints, link-local and multicast
  ranges are blocked in every mode, with no override.
- **A user-supplied host is untrusted input.** The raw target descriptor is off
  by default and production configuration refuses to start with it on.
- **Production fails closed.** Missing issuer, JWKS, audience, scopes or
  destination policy — or development auth left on — and the process exits
  before opening a port, listing every reason. Measured as a real process:
  `tests/security/test_startup_refusal.py` starts `python -m
  mainframe_gateway` and asserts exit 78 (`EX_CONFIG`), and the CI container
  job asserts the same of the image.
- **Gateway identity is not mainframe identity.** The host-authentication
  provider is a separate abstraction and is never handed the caller's bearer
  token. Unconfigured, it says so: `hostAuthenticated: false` with an
  explanation, not a guess.
- **Non-display fields are masked inside the worker**, before a snapshot
  object exists, so no code path can return or log them.

- **`tls: required` means certificate *and* hostname.** A connection where
  either was not verified is closed rather than used, and reports 502
  `TLS_HANDSHAKE_FAILED` with `retrySafe: false` — not a timeout a caller
  would retry. There is no value in the enumeration meaning "try TLS and fall
  back". This was a real defect until a real certificate was presented to it:
  see `docs/testing/VERIFICATION.md`.

Not done: no **mainframe** speaking TLS has been reached — the TLS peer is a
proxy in front of one, so the gateway's half is measured and a host's TLS
stack is not. There is no human-approval UI, only the binding
(`ApprovalGrant` ties a grant to the session, action, parameter fingerprint,
policy version, screen version and an expiry). `SECURITY.md` lists the rest.

---

## Integration testing, against a real host

Mock-only testing is not acceptable evidence that this gateway talks to a
mainframe, and this repository does not pretend otherwise.

**`lab/protocol-server`** is a real TN3270E server: real telnet negotiation,
real 3270 datastreams, EBCDIC, field attributes, and sixteen selectable
failure scenarios (delayed response, no screen update, permanent keyboard
lock, late unlock, device-type reject, connection reset, partial data,
malformed negotiation, size change, host disconnect after Enter, slow
connect). `tests/protocol` runs the adapter against it over a real socket, and
`tests/protocol/test_bit6_table.py` proves the fixture's own 3270 address and
attribute constants against the terminal library's, so the fixture cannot
agree with the adapter by sharing a mistake.

It is **not** a mainframe, and no amount of it adds up to integration
evidence. `lab/hercules` is the real environment — Hercules with MVS 3.8J —
and **it has now run**: 21 tests in `tests/integration`, five times, against
`praths/mvs-tk5@sha256:acd4520…` on loopback. The host reports itself as
`MVS 3.8j Level 8505` on Hercules `4.8.0.11457-SDL-DEV`.
`docs/testing/VERIFICATION.md` is the record: the digest, the console
messages, the captured run, and the seven things the real host taught us.

What a pass there means, precisely: a negotiated TN3270 session; a screen a
mainframe wrote with the fields it defined; an AID transmitted, the keyboard
locking and unlocking, and the host **erasing a field this gateway had typed
into**, which only the host can do; search, extraction, readiness predicates
and typed timeouts against real host text; a stale screen version refused on a
real screen; and two concurrent sessions on two devices the host itself names.

What it does not mean, and is not described as meaning anywhere: no
application logon (the suite takes no credentials and `hostAuthenticated`
stays false), no TN3270E (this host does not offer it, and the gateway
correctly reports `tn3270e: false` when asked for it), no non-display field on
a host, no TLS, and nothing at all about modern z/OS — MVS 3.8J is a 1981
system.

A clone of this repository will see that stage as **not executed**, because it
ships no mainframe image and will not redistribute one. Set
`MFG_LAB_HERCULES_IMAGE` and run `make lab-up`; `lab/hercules/README.md` has
the details and the two container settings that are easy to get wrong.
Otherwise `make test-integration` probes port 3270, finds nothing, prints
`INTEGRATION STAGE: NOT EXECUTED` and exits **3** — distinct from a pass (0)
and a failure (1) — and `make verify` records it as `not_executed` and marks
`phase2_real_terminal_execution` as **NOT MET**. There is no flag that turns
that into a pass.

---

## Verification

```bash
make verify
```

Runs every layer and writes `verification-report.json`: per stage, what it
proves, its status (`passed` / `failed` / `not_executed`) and the tail of its
output; then the release gates and the highest claim the run supports. Run the
layers individually with `make lint`, `make typecheck`, `make test-unit`,
`make test-security`, `make test-protocol`, `make test-api`,
`make test-contract`, `make test-resilience`, `make test-concurrency`,
`make test-integration`, `make test-tls`.

`docs/api/openapi.json` is generated, never hand-edited. `make openapi`
followed by a clean `git diff` is the proof that the committed contract is the
contract the server serves, and `tests/contract` fails if they diverge.

---

## Configuration

Every setting is an environment variable prefixed `MFG_`. Unknown variables
are rejected rather than ignored. The ones that decide whether a deployment is
safe:

| Variable | Default | Why it matters |
|---|---|---|
| `MFG_ENVIRONMENT` | `development` | `production` turns on the fail-closed checks below |
| `MFG_OIDC_ISSUER` | — | required in production; exact match, no prefix matching |
| `MFG_OIDC_JWKS_URL` | — | required in production; **never** read from a token |
| `MFG_OIDC_AUDIENCE` | — | required in production, or a token for any other service passes |
| `MFG_OIDC_REQUIRED_SCOPES` | — | required in production |
| `MFG_POLICY_FILE` | — | the approved destination list; absent means no destinations |
| `MFG_DEV_AUTH_ENABLED` | `false` | refuses to start in production |
| `MFG_ALLOW_RAW_TARGET_DESCRIPTOR` | `false` | caller-named host and port; refused in production |
| `MFG_ALLOW_PRIVATE_DESTINATIONS` | `false` | the narrow lab exception; refused in production |
| `MFG_HOST_TLS_TRUST_STORE` | — | CA bundle for mainframe TLS. Missing or unreadable stops startup rather than failing every session later |
| `MFG_SESSION_SWEEP_INTERVAL_SECONDS` | `15` | drives expiry and dead-worker reclamation |

Start with a bad configuration and the process exits 78 (`EX_CONFIG`) before
binding a port, naming every problem.

---

## Troubleshooting

| Symptom | What it means |
|---|---|
| `make lab-up` exits 3 with "INTEGRATION LAB NOT AVAILABLE" | you have not supplied a mainframe image. Read `lab/hercules/README.md`. Nothing was substituted for it |
| `address already in use` on 8080 or 3271 | set `MFG_PORT` or `FIXTURE_PORT`; `make fixture-down` stops a fixture left running |
| `DEVICE_TYPE_REJECTED` | the host refused the device type you asked for. `GET /capabilities` lists what this build requests; the target policy lists what is approved |
| `GEOMETRY_UNSUPPORTED` | the negotiated screen is not one this deployment works with. The session reports `geometry` and `alternateGeometry`; a 3278-3 starts at 24×80 and only moves to 32×80 on Erase/Write Alternate |
| `CONNECT_TIMEOUT` | nothing answered. `.venv/bin/python scripts/lab/probe_tn3270.py --port 3270` distinguishes "the port is open" from "a TN3270 server is listening" |
| 502 `TLS_HANDSHAKE_FAILED` | the certificate or the hostname did not verify. The message carries the OpenSSL reason. Not retryable: `retrySafe: false`. Check `MFG_HOST_TLS_TRUST_STORE` and that the target's `host` is the name on the certificate |
| `TOKEN_INVALID` / `TOKEN_EXPIRED` | the gateway verifies against its *configured* issuer and JWKS. A token from another issuer is invalid here however well-formed it is |
| `TARGET_NOT_AUTHORIZED` / `TARGET_ADDRESS_BLOCKED` | the target id, hostname, resolved address, port, device type or TLS mode is not approved for this tenant. The message says which |
| `SESSION_NOT_FOUND` | either it does not exist or it is not yours. The gateway does not distinguish those for you, deliberately |
| `SESSION_LOST` | the worker that held the terminal is gone. `failureReason` says why — dead worker, expired lease, host hang-up. A new session is required |
| `KEYLOCK_TIMEOUT` | the keyboard never unlocked. The host is still working, or it is waiting for something you have not sent |
| `TEXT_NOT_FOUND` / `SCREEN_TIMEOUT` | the text never appeared. Screens are fixed-width and right-trimmed on output; a match never spans a row boundary |
| `ACTION_TIMEOUT` with `transmitted: true` | reported as `UNKNOWN_OUTCOME`, not a failure. Establish what the host did before resubmitting; the gateway will not retry it |
| `WORKER_TERMINATED` | the worker died mid-action. If the action could transmit, the outcome is unknown and the session needs reconciling |
| `exec format error` from Docker | the image's architecture does not match the machine's. `make lab-up` prints both; images for either exist, so check rather than assume |
| The lab container exits seconds after `docker run` | it needs a tty: the TK5 entrypoint puts the Hercules console on it. `make lab-up` and `lab/hercules/compose.yaml` both pass one |
| `tests/integration` fails saying a device was left inside an application | a VTAM `LOGON` was issued on that terminal and no 3270 client can take it back. `make lab-down && make lab-up` |

---

## Deploying it

`docs/operations/DEPLOYMENT.md` is the runbook: the smallest real deployment,
the container and Compose stack, liveness against readiness, what to alert on,
the configuration that matters, and the known limitations — including that a
hostname resolving to several addresses may be reached at one the host is not
listening on, which is measured and not fixed.

```bash
docker build -f deploy/docker/Dockerfile -t mainframe-gateway:dev .
```

```bash
MFG_PUBLISH_PORT=18080 docker compose -f deploy/compose/compose.yaml up -d
```

There is no Helm chart, on purpose. Nothing here has a Kubernetes cluster to
apply one to, and an untested chart is not a deliverable.

---

## Contributing and licence

Apache-2.0 (`LICENSE`). Start with [CONTRIBUTING.md](CONTRIBUTING.md); the
working agreement behind it — including the rule that no claim is upgraded
from "builds" to "tested" to "verified" without the evidence to match — is in
[CLAUDE.md](CLAUDE.md). `docs/testing/TEST_MATRIX.md` and
`verification-report.json` are the authority on what has actually been run,
`docs/testing/VERIFICATION.md` carries the captured evidence, `SECURITY.md`
has the reporting process and the honest limits, and `CHANGELOG.md` records
what changed.
