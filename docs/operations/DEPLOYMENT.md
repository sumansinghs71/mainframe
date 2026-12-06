# Deploying and running the gateway

What has been run, how to run it, and what will go wrong. Every command and
every output in this file was executed; where something has not been run, it
says so rather than describing how it would probably behave.

---

## What exists

| | State |
|---|---|
| `python -m mainframe_gateway` | **run.** Serves over HTTP; `scripts/lab/smoke.sh` drives it end to end |
| `deploy/docker/Dockerfile` | **built and run**, and used to drive a real mainframe |
| `deploy/compose/compose.yaml` | **run**, against the Hercules lab |
| `.github/workflows/verify.yml` | **written.** Its container and contract logic was executed locally; no run has happened on a GitHub runner yet |
| `deploy/helm` | **nothing.** No chart is shipped, because nothing here has a Kubernetes cluster to apply one to. An untested chart is not a deliverable |
| Mode B (PostgreSQL, distributed) | **modelled, no store.** Run a single process |

---

## The smallest real deployment

One process, one approved destination, OIDC in front of it.

```bash
export MFG_ENVIRONMENT=production
export MFG_MODE=standalone          # see "one process only" below
export MFG_HOST=0.0.0.0
export MFG_PORT=8080

export MFG_OIDC_ISSUER=https://issuer.example.com
export MFG_OIDC_JWKS_URL=https://issuer.example.com/.well-known/jwks.json
export MFG_OIDC_AUDIENCE=mainframe-gateway
export MFG_OIDC_REQUIRED_SCOPES='["mainframe:session"]'

export MFG_POLICY_FILE=/etc/mainframe-gateway/policy.json
export MFG_HOST_TLS_TRUST_STORE=/etc/mainframe-gateway/ca.pem

python -m mainframe_gateway
```

It will not start if any of that is missing. That is the design, and it is
the first thing to try:

```
$ MFG_ENVIRONMENT=production python -m mainframe_gateway; echo "exit $?"
refusing to start in production with this configuration:
  - oidc_issuer is unset: no token issuer would be verified.
  - oidc_jwks_url is unset: signing keys would have to come from the token itself.
  - oidc_audience is unset: a token minted for any other service would pass.
  - policy_file is unset: there would be no approved destination list, and deny-by-default would have nothing to allow.
  - mode=standalone has a non-durable in-memory registry; use distributed in production.
exit 78
```

Every objection at once, so they are fixed in one pass. **78** is `EX_CONFIG`:
an orchestrator should treat it as "do not keep restarting me".

`mode=standalone` is listed there and is the one objection you may have to
accept for now — see below.

---

## In a container

```bash
docker build -f deploy/docker/Dockerfile -t mainframe-gateway:dev .
```

Built from this repository: 209 MB, two stages, no build tooling in the
runtime layer, runs as uid 10001, and `TNZ_LOGGING=""` is pinned in the image
so nothing in it can leave a `tnz.log` with screen contents in it.

```bash
MFG_PUBLISH_PORT=18080 docker compose -f deploy/compose/compose.yaml up -d
curl -s localhost:18080/health/ready | python -m json.tool
```

Observed, with the Hercules lab running on the host:

```json
{
    "status": "ok",
    "mode": "standalone",
    "role": "api+worker",
    "checks": {
        "identity": "development tokens (not for production)",
        "destinationPolicy": "1 approved target(s), policy version compose-v1",
        "workers": "0 running",
        "sessionStore": "in-memory, not durable: a restart loses every session"
    },
    "version": "0.1.0"
}
```

Readiness reports what it is missing rather than hiding it: that line about
development tokens is the point of the endpoint.

The containerised gateway then drove the mainframe: a session that came up
`READY` on the Hercules welcome screen naming device `0:00C0`, a `Clear`
transmitted in 12 ms, the TK5 logon panel back with 137 fields and the cursor
at row 23 column 12, `mfg_sessions_active` going 1 → 0 on close, and an audit
log with no screen contents in it. The transcript is in
`docs/testing/VERIFICATION.md`.

The development token endpoint is at `POST /dev/token`, and it is **not
mounted at all** unless `MFG_DEV_AUTH_ENABLED` is true — not merely guarded,
so there is no handler in production that has to remember to refuse.

### What the compose file does that is easy to miss

- `init: true`. The gateway spawns one worker process per session. A worker
  left behind is a terminal left open on a mainframe.
- Exec-form `ENTRYPOINT`, so `SIGTERM` reaches the gateway rather than a
  shell. Its shutdown stops every worker.
- Published on `127.0.0.1` only. In a real deployment there is a reverse proxy
  terminating TLS in front of this; the gateway serves plain HTTP and does not
  pretend otherwise.
- `cap_drop: ALL` and `no-new-privileges`. The gateway needs outbound sockets
  and subprocesses, and nothing else.

---

## Health, readiness and metrics

| Endpoint | Answers | Touches a mainframe? |
|---|---|---|
| `GET /health/live` | is this process running | **no**, deliberately |
| `GET /health/ready` | can it accept work in its role | no |
| `GET /metrics` | Prometheus | no |

Liveness never contacts a host: a mainframe being down is not a reason for an
orchestrator to restart the gateway. Readiness returns **503** when no token
could be verified at all, which is the one state where accepting traffic is
worse than refusing it.

`/metrics` is not in the OpenAPI document and is asserted absent from it by
`tests/contract`. Labels are low cardinality on purpose — no session id, user
id or transaction reference — because a metrics endpoint is usually less
protected than the API, and those labels would publish identifiers through it.

Worth alerting on:

| Metric | Why |
|---|---|
| `mfg_sessions_active` against `MFG_MAX_SESSIONS_TOTAL` | a quota ceiling refuses new work |
| `mfg_action_seconds_count{outcome="unknown"}` | **any** non-zero rate. An unknown outcome is a submission nobody can say landed or not |
| `mfg_action_seconds_count{outcome="timeout"}` | a host that is slower than the caller's deadline |
| `mfg_worker_start_seconds` | worker startup is on the session-creation path |
| `mfg_session_creation_contention_total` | callers reusing one `clientSessionId` while a creation with it is still in flight. Not an authorization denial, and deliberately not counted as one |

---

## Configuration that matters most

Full list in `src/mainframe_gateway/config/settings.py`; each is `MFG_` plus
the field name, upper-cased.

| Setting | Note |
|---|---|
| `MFG_POLICY_FILE` | **required in production.** Deny by default; no file, no destinations |
| `MFG_HOST_TLS_TRUST_STORE` | CA bundle for mainframe TLS. Missing or unreadable stops startup |
| `MFG_ALLOW_RAW_TARGET_DESCRIPTOR` | leave false. True lets callers name their own host and port |
| `MFG_ALLOW_PRIVATE_DESTINATIONS` | refused in production. Metadata ranges stay blocked regardless |
| `MFG_MAX_SESSIONS_TOTAL`, `_PER_TENANT` | a mainframe has a finite number of terminals; this is the gateway's half of that |
| `MFG_IDLE_TIMEOUT_MS` | an abandoned session holds a real terminal. The sweep reclaims it |
| `MFG_SESSION_SWEEP_INTERVAL_SECONDS` | how often that runs |
| `MFG_REDACT_SCREENS_IN_LOGS` | cannot be off in production |
| `MFG_AUDIT_SINK` | `none` is refused in production |

### The destination policy

Every field is required. An omitted `allowedNetworks` would read as "no
address restriction", and that is how deny-by-default quietly becomes
allow-by-default, so an omission is a load error rather than a default.

```json
{
  "targetId": "payments-cics",
  "host": "mainframe.example.com",
  "port": 992,
  "tls": "required",
  "trustStore": "/etc/mainframe-gateway/ca.pem",
  "environment": "production",
  "tenants": ["payments"],
  "principals": ["svc-payments-*"],
  "allowedHostnames": ["mainframe.example.com"],
  "allowedNetworks": ["10.12.0.0/16"],
  "deviceTypes": ["IBM-3278-2-E"],
  "allowedActions": ["*"],
  "maxSessions": 10,
  "requireExpectedScreenVersionFor": ["pressKey:Enter"],
  "requireApprovalFor": []
}
```

`allowedNetworks` is the check that survives DNS rebinding: the name has to
match a pattern, and then every address it actually resolved to has to fall in
a listed range.

`requireExpectedScreenVersionFor` is worth setting for every submitting key on
a production target. It makes the caller prove it measured the screen it is
acting on, which is the difference between "press Enter" and "press Enter on
the screen I think is there".

---

## Known limitations

Operationally relevant, measured, and not fixed.

**One process only.** Standalone mode serialises actions per session with
process-local locks. Two gateway processes do not serialise against each
other, and the session registry is in memory, so a restart loses every
session — a session being a live terminal connection, which cannot be
recovered by a new process anyway. `production_problems()` reports
`mode=standalone` as a production objection for exactly this reason, and
`distributed` has no store behind it yet. Run one process, and accept that a
restart drops sessions.

**Address selection is not configurable.** The policy checks every address a
hostname resolves to, then connects to one of them. A name with both A and
AAAA records may be reached at an address the host is not listening on — which
this project hit directly: a `localhost` target resolved to `::1`, Hercules
listens on IPv4 only, and the connection was refused with
`ConnectionRefusedError: ('::1', 3270)`. There is no retry over the remaining
addresses. Until there is, name a target by an address, or by a hostname with
one address family.

**A plaintext target is reached at the address; a TLS target by name.** This
looks like an inconsistency and is deliberate. Plaintext has nothing but the
address check defending it, so it uses the resolved, checked literal. TLS
needs a name to verify, and a certificate a trusted CA issued for that exact
name is a stronger control than pinning an address with no identity check at
all. `ConnectionSpec`'s docstring argues it in full.

**Two creations with one `clientSessionId` are serialised, and the wait is
bounded.** `create` holds a per-tenant, per-`clientSessionId` lock across
"look for an existing session, then make one", which is what stops two
concurrent requests opening two terminals for one logical request. The lock is
acquired with a budget of the effective connect timeout plus five seconds, and
a creation that cannot get it inside that budget is refused **409
`SESSION_BUSY`** with `retrySafe: true` and a message naming the id and the
budget. Retry, or use a different `clientSessionId` if that one's session is
not wanted.

The budget exists because the lock had none, and a creation can outlast its
own `connectTimeoutMs`: with the lab's terminals exhausted, Hercules accepted
the TCP connection and negotiated telnet but never assigned a device, and one
create sat there indefinitely. Every later request with that same
`clientSessionId` blocked on the lock with no reply and no error — a fresh id
answered in 0.4 s while the stale one was still waiting at 70 s. Measured
after the fix, against the same silent host: the waiter was refused in 6.02 s,
and the holder's own request ended `CONNECT_TIMEOUT` with `ambiguous: false`.

**Idle timeout is not a host timeout.** The gateway reclaims an idle session
after `MFG_IDLE_TIMEOUT_MS`. Whatever the mainframe does with its own idle
terminals is the mainframe's business, and a host that drops a session first
surfaces as a `LOST` session with a reason.

**`UNKNOWN_OUTCOME` is a real answer and needs a human.** Once an AID is on
the wire, a lost connection or a dead worker is not evidence the host did not
act. The gateway reports `UNKNOWN`, never retries under an idempotency key,
and leaves it there. Anything built on this must have somewhere for that to
go.

---

## When something breaks

| Symptom | Cause |
|---|---|
| Exit 78 at startup | configuration. The message lists every reason |
| `/health/ready` is 503 | no identity configured: no token can be verified |
| Every session 403 `TARGET_UNKNOWN` | the caller's `targetId`, tenant or principal is not in the policy |
| Every session 403 `TARGET_ADDRESS_BLOCKED` | the name resolved outside `allowedNetworks`. The message names the address |
| Session 502 `TLS_HANDSHAKE_FAILED` | the certificate or the hostname did not verify. `retrySafe: false`, and the message carries the OpenSSL reason — `Hostname mismatch…` or `unable to get local issuer certificate` |
| Session 504 `CONNECT_TIMEOUT` with `ConnectionRefusedError ('::1', ...)` | address family. See known limitations |
| Session 409 `SESSION_BUSY` | another creation with the same `clientSessionId` is still in progress and did not finish inside the lock budget. `retrySafe: true`: retry, or use a different id if that one's session is not wanted |
| Actions 409 `SCREEN_VERSION_CONFLICT` | the screen moved under the caller. Re-read and decide; do not retry blindly |
| Actions 409 on every `pressKey` | the target requires `expectedScreenVersion` for that key. Supply one |
| `UNKNOWN_OUTCOME` | see above. Never retried automatically |
| Sessions `LOST` with `failureReason` | the worker died or the host hung up. The reason distinguishes them |
| A quota that never frees | the sweep reclaims on its interval; check `MFG_SESSION_SWEEP_INTERVAL_SECONDS` |
| A `tnz.log` appears anywhere | the terminal library's own logging, which writes a relative path and emits screen contents at debug. `TNZ_LOGGING=""` must be set; it is, in the adapter, the worker env and the image |
