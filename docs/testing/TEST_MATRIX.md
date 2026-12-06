# Test matrix

The authority on what has been run. Update it in the same commit as the work,
not afterwards.

Four claim levels, and they are not interchangeable:

- **written** — the code exists.
- **builds** — it imports and starts; the contract it publishes is the one it
  serves.
- **tested** — automated tests exercised it against a real socket or a real
  process.
- **verified** — it ran against a real host operating system over TN3270.

`verification-report.json`, written by `make verify`, is the machine-readable
form of this table. Last run on this machine, with the lab up: **11 stages
passed, 0 failed, 0 not executed**, and all four release gates MET.
`docs/testing/VERIFICATION.md` records what that run was executed against.

---

## By capability

| Capability | Level | Where | Notes |
|---|---|---|---|
| Session create / read / close over REST | **tested** | `tests/api` | Through a real worker process and a real socket |
| Idempotent creation on `clientSessionId` | **tested** | `tests/api`, `tests/concurrency` | Including four concurrent creates with one id |
| Opaque server-generated session id | **tested** | `tests/api` | Asserted distinct from the client's correlation id |
| Gateway vs host authentication reported separately | **tested** | `tests/api` | `hostAuthenticated: false` with no provider configured |
| One-based coordinates, validated against negotiated geometry | **tested** | `tests/unit/test_coordinates.py`, `tests/api` | Hypothesis round-trip over the whole buffer |
| Text and keys as different typed inputs | **tested** | `tests/unit/test_keys_and_text.py`, `tests/api` | 11 mnemonic look-alikes stay text |
| Closed key enumeration with no semantics attached | **tested** | `tests/unit/test_keys_and_text.py` | Structural test: the module exports no meaning for PF3 |
| Search, extract (region / EOL / anchor / field) | **tested** | `tests/api`, `tests/protocol` | Matches never span a row boundary |
| Field editing with length, numeric and fingerprint checks | **tested** | `tests/api` | Fingerprint checked before field existence |
| Non-display field redaction | **tested** | `tests/api`, `tests/protocol` | Masked in `observe()`, so every read path inherits it |
| Screen version as optimistic concurrency | **tested** | `tests/api`, `tests/concurrency` | Two concurrent `Enter`s: one 200, one 409 |
| `UNKNOWN_OUTCOME` on an unobserved submission | **tested** | `tests/resilience` | Host disconnects after Enter; never retried |
| Typed timeout codes (`KEYLOCK_TIMEOUT`, `SCREEN_TIMEOUT`) | **tested** | `tests/api`, `tests/protocol` | A timeout is never an ordinary success |
| TN3270E negotiation, device type, functions | **tested** | `tests/protocol` | Against `lab/protocol-server` |
| Plain TN3270 negotiation | **tested** | `tests/protocol` | |
| Device-type rejection | **tested** | `tests/protocol` | Surfaces through `seslost`, not out of `wait()` |
| 3270 datastream: SF / SBA / IC, WCC, field attributes | **tested** | `tests/protocol/test_bit6_table.py` | Fixture constants proved against the library's own |
| EBCDIC round trip | **tested** | `tests/protocol` | Fixture decodes what the adapter typed |
| Keyboard lock and unlock timing | **tested** | `tests/protocol` | Permanent lock, late unlock, never-unlock scenarios |
| Connection reset, partial data, malformed negotiation | **tested** | `tests/protocol` | |
| Worker protocol framing (NDJSON, size limits, correlation) | **tested** | `tests/unit/test_worker_protocol.py` | Oversize on read and write, unparseable output, EOF |
| One worker per session; cross-session refusal | **tested** | `tests/resilience`, `tests/concurrency` | Distinct pids asserted |
| Killed worker → `LOST` with a reason | **tested** | `tests/resilience` | Real `SIGKILL` |
| Quota released when a session is lost | **tested** | `tests/resilience` | Via the sweep |
| Idle expiry and reclamation by the background sweep | **tested** | `tests/resilience` | |
| Ownership leases and fencing tokens | **tested** | `tests/resilience`, `tests/unit/test_lifecycle.py` | A fenced-out owner cannot renew |
| Graceful shutdown stops every worker | **tested** | `tests/resilience` | |
| Serial mutating actions per session | **tested** | `tests/concurrency` | Eight concurrent writers, one field |
| Independent concurrent sessions | **tested** | `tests/concurrency` | |
| Cross-tenant and cross-principal isolation | **tested** | `tests/api`, `tests/concurrency`, `tests/security` | 404, not 403 |
| OIDC token verification (signature, alg, iss, aud, exp, scopes) | **tested** | `tests/security/test_token_verification.py` | Against locally generated keys |
| `alg=none` and HS/RS confusion refused by configuration | **tested** | `tests/security` | Cannot be configured at all |
| JWKS never taken from a token claim | **tested** | `tests/security` | |
| Production fail-closed configuration | **tested** | `tests/security` | Every missing requirement listed |
| SSRF: metadata, link-local, loopback, private ranges | **tested** | `tests/security/test_ssrf_and_targets.py` | Blocked in every mode |
| DNS rebinding | **tested** | `tests/security` | Every address `getaddrinfo` returns is checked |
| Destination policy: omitted restriction is an error | **tested** | `tests/security` | |
| OpenAPI 3.1 contract matches the application | **tested** | `tests/contract` | `make openapi` + clean `git diff` |
| Bearer security scheme declared in the contract | **tested** | `tests/contract` | Not an `Authorization` header parameter |
| **A real host operating system over TN3270** | **verified** | `tests/integration` | MVS 3.8J under Hercules, 21 tests. See below |
| Plain TN3270 negotiation against a host | **verified** | `tests/integration` | And TN3270E correctly reported as *not* granted |
| A screen a mainframe wrote, with the fields it defined | **verified** | `tests/integration` | Geometry, cursor, fingerprint, and the device number the host names |
| An AID transmitted to a host, and the host's reply observed | **verified** | `tests/integration` | The host erases a field this gateway typed into |
| Search and extraction against real host text | **verified** | `tests/integration` | |
| Readiness predicates and typed timeouts against a host | **verified** | `tests/integration` | A real deadline, and `SCREEN_TIMEOUT` rather than a success |
| Screen version as concurrency control against a host | **verified** | `tests/integration` | A stale version is a 409 on a real screen |
| Independent concurrent sessions on a host | **verified** | `tests/integration` | Two sessions, two devices, both named by the host |
| TLS to a host | **written** | — | No TLS handshake has ever been performed |
| Mode B: PostgreSQL metadata, distributed ownership | **written** | — | Modelled in the registry and lifecycle; no store |
| Human approval workflow | **written** | `tests/security` covers the binding | `ApprovalGrant.covers` is tested; there is no UI |
| Python SDK, Java SDK, MCP integration | **not started** | — | |
| Helm chart, container image, Compose stack | **not started** | — | |
| Performance and throughput | **not measured** | — | No number will be published that was not measured |

---

## The integration gate

`phase2_real_terminal_execution` is **MET**, as of 2026-12-06.

21 tests in `tests/integration` ran against MVS 3.8J on Hercules, reached over
TN3270 on loopback. `docs/testing/VERIFICATION.md` has the image digest, the
host's own version strings, the console messages, the captured run, and the
seven things the real host taught us that no fixture could.

What that does **not** cover, listed here as well as there because this table
is where people look for the limit of a claim:

| Still not covered | Claim level |
|---|---|
| An application logon (TSO). The suite takes no credentials and never signs on | **not executed** |
| TN3270E against a host. This host does not offer it | **tested** — fixture only |
| A non-display (password) field on a host. No screen reached has one | **tested** — fixture only |
| TLS to a host. No handshake has ever been performed by this code | **written** |
| An idle-timeout expiry against a host | **tested** — fixture only |
| Modern z/OS. MVS 3.8J is a 1981 system | **not executed** |
| Throughput, latency, more than three concurrent sessions | **not measured** |

When the lab is absent, `make test-integration` probes 127.0.0.1:3270, finds
nothing, prints `INTEGRATION STAGE: NOT EXECUTED` and exits 3 — distinct from
a pass (0) and a failure (1). `make verify` records it as `not_executed` and
drops `highestClaimSupported` back to `tested`. Nothing substitutes for the
mainframe, and no flag makes a missing one look present; when a host was
expected and is not there, the suite fails rather than skips.

`lab/protocol-server` is a real TN3270E server and the adapter is tested
against it over a real socket. That is evidence about the protocol
implementation. It is not evidence about a host operating system, and this
document does not list it as such.

---

## What `tests/integration` covers

The checklist the gate required. Every line now has a test, except the two
marked otherwise -- marked rather than quietly dropped.

In order, because each depends on the last:

1. TCP connect and telnet negotiation.
2. Device type requested and the device type granted.
3. The initial screen: non-empty, correct dimensions, cursor where the host
   put it.
4. Typing into an input field, then Enter; the host's new screen observed.
5. Keyboard lock during the submission and unlock after it.
6. PF-key navigation, and a return to the first screen. **Not covered
   against the host**: the screens reachable without logging on define no PF
   keys, and there is no first screen to return to -- see finding 1 in
   `VERIFICATION.md`. Covered against the fixture instead.
7. Search and coordinate extraction against real host text.
8. A readiness predicate on an expected screen with a real deadline, and a
   real timeout that reports `SCREEN_TIMEOUT` rather than a success.
9. Session close, and the host connection actually closing.
10. Repeated creation on the same target, and two concurrent sessions on
    devices the host itself names.
11. A long-running session past the idle timeout, confirming the sweep.
    **Not covered against the host**: the idle timeout is ten minutes and the
    suite runs in thirteen seconds. Covered in `tests/resilience`.
12. A result that distinguishes itself in the report from a fixture pass.
    `make verify` records the integration stage separately and sets
    `highestClaimSupported` to `verified` only when that stage passed.
