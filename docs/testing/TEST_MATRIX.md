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
form of this table. Last run on this machine: 10 stages passed, 0 failed,
1 not executed.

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
| **A real host operating system over TN3270** | **not executed** | `tests/integration` (not written) | See below |
| TLS to a host | **written** | — | No TLS handshake has ever been performed |
| Mode B: PostgreSQL metadata, distributed ownership | **written** | — | Modelled in the registry and lifecycle; no store |
| Human approval workflow | **written** | `tests/security` covers the binding | `ApprovalGrant.covers` is tested; there is no UI |
| Python SDK, Java SDK, MCP integration | **not started** | — | |
| Helm chart, container image, Compose stack | **not started** | — | |
| Performance and throughput | **not measured** | — | No number will be published that was not measured |

---

## The integration gate

`phase2_real_terminal_execution` is **NOT MET**.

No Hercules/MVS environment has ever run against this code. Specifically:

- `MFG_LAB_HERCULES_IMAGE` is unset. This repository ships no operating-system
  image and will not redistribute one.
- The development machine is arm64 (Apple silicon); published MVS 3.8J/TK5
  images are amd64, so emulation is required.
- `tests/integration` is therefore empty.

`make test-integration` probes 127.0.0.1:3270, finds nothing, prints
`INTEGRATION STAGE: NOT EXECUTED` and exits 3 — distinct from a pass (0) and a
failure (1). `make verify` records it as `not_executed`. Nothing substitutes
for the mainframe, and no flag makes a missing one look present.

`lab/protocol-server` is a real TN3270E server and the adapter is tested
against it over a real socket. That is evidence about the protocol
implementation. It is not evidence about a host operating system, and this
document will not list it as such.

A pass against MVS 3.8J would also not be evidence of modern z/OS
compatibility.

---

## What `tests/integration` must cover when the lab exists

In order, because each depends on the last:

1. TCP connect and telnet negotiation.
2. Device type requested and the device type granted.
3. The initial screen: non-empty, correct dimensions, cursor where the host
   put it.
4. Typing into an input field, then Enter; the host's new screen observed.
5. Keyboard lock during the submission and unlock after it.
6. PF-key navigation, and a return to the first screen.
7. Search and coordinate extraction against real host text.
8. A readiness predicate on an expected screen, with a real deadline.
9. Session close, and the host connection actually closing.
10. Repeated creation on the same target, and two concurrent sessions.
11. A long-running session past the idle timeout, confirming the sweep.
12. A result that distinguishes itself in the report from a fixture pass.
