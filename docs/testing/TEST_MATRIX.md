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
form of this table. Last run on this machine, with the lab up: **12 stages
passed, 0 failed, 0 not executed**, and all five release gates MET.
`docs/testing/VERIFICATION.md` records what that run was executed against.

---

## By capability

| Capability | Level | Where | Notes |
|---|---|---|---|
| Session create / read / close over REST | **tested** | `tests/api` | Through a real worker process and a real socket |
| Idempotent creation on `clientSessionId` | **tested** | `tests/api`, `tests/concurrency` | Including four concurrent creates with one id |
| A creation waiting on another with the same id is refused, not hung | **tested** | `tests/resilience/test_creation_contention.py` | Against a listener that accepts and says nothing. The lock budget is the connect timeout plus 5 s; over it, 409 `SESSION_BUSY`. Measured against the running gateway too: refused in 6.02 s |
| A connect that never completes is `CONNECT_TIMEOUT`, not `ACTION_TIMEOUT` | **tested** | `tests/resilience/test_creation_contention.py` | `ambiguous: false`. It reported `ambiguous: true` before the fix, which claims the host may have acted on a session that never connected |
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
| Production fail-closed configuration | **tested** | `tests/security` | Every missing requirement listed, and asserted as a real process: exit 78, `EX_CONFIG` |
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
| **TLS to a host: a real handshake, certificate and hostname verified** | **tested** | `tests/integration/test_host_tls.py` | 7 tests through `lab/tls-proxy` in front of the real MVS system. Three certificates: valid, valid-for-the-wrong-name, untrusted CA |
| `tls: required` closes a connection that did not verify both | **tested** | `tests/integration/test_host_tls.py` | 502 `TLS_HANDSHAKE_FAILED`, `retrySafe: false`, with the OpenSSL reason. The code was declared in the first commit and raised by nothing |
| A lost session classified by the exception's type, not its text | **tested** | `tests/unit/test_lost_session_classification.py`, `tests/integration/test_host_tls.py` | 5 unit tests over the `seslost` triple, including the negative half: a refused connection is not a TLS failure |
| A per-target or gateway-wide private CA bundle | **tested** | `tests/integration/test_host_tls.py` | The same certificate accepted with the bundle and refused without it |
| A trust store that is absent, or set on a plaintext target | **tested** | `tests/integration/test_host_tls.py` | A load-time error, not a per-session failure later |
| A mainframe that speaks TLS itself | **not executed** | — | The TLS peer is a proxy. The gateway's half is measured; a host's TLS stack is not |
| Mode B: PostgreSQL metadata, distributed ownership | **written** | — | Modelled in the registry and lifecycle; no store |
| Human approval workflow | **written** | `tests/security` covers the binding | `ApprovalGrant.covers` is tested; there is no UI |
| Postman collection | **tested** | `examples/postman`, `scripts/verification/run_postman.py` | Generated from the contract; all 44 requests sent to the real host, twice. The JavaScript test scripts in it are not executed by that runner |
| Python SDK, Java SDK, MCP integration | **not started** | — | |
| Container image | **builds**, and run | `deploy/docker/Dockerfile` | Built, started, and used to drive the real mainframe from inside a container |
| Compose stack | **builds**, and run | `deploy/compose/compose.yaml` | Run against the Hercules lab; serves readiness, which names what it is missing |
| CI | **written** | `.github/workflows/verify.yml` | Every layer that runs without a mainframe, on 3.12 and 3.13; the two that need one are recorded as not executed and gate nothing. No run on a GitHub runner yet |
| Helm chart | **not started** | — | Deliberately absent: nothing here has a Kubernetes cluster to test a chart against, and an untested chart is not a deliverable |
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
| TLS *to the mainframe itself*. The handshake is with a proxy in front of it | **tested** — see the transport gate below |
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

## The transport-security gate

`transport_security_to_the_host` is **MET**, as of 2026-12-06. It is not one
of the four phases the brief set; it exists because "TLS is implemented" and
"TLS verifies what it claims to" turned out to be different statements, and
only the first was true.

`tls: required` was written in the first commit, mapped to explicit
`(secure, verifycert)` arguments, and documented as certificate **and**
hostname verification. The terminal library takes `check_hostname` from an
environment variable and from nothing else, and nothing was setting it. So
`required` accepted any in-date certificate any trusted CA had ever issued,
for any name.

That is not a theory. The fix was reverted and the test rerun: the gateway
answered **201 READY** with
`"secure": true, "certificateVerified": true, "hostnameVerified": false`, and
served real mainframe screens, while connected to `localhost` and presented a
certificate issued for `other.lab.invalid`.

What the gate now covers: a real handshake against a real chain, followed by
real TN3270 to MVS; a refusal for a valid certificate with the wrong name; a
refusal for an untrusted CA; the trust store being the thing that makes the
difference; and two configuration errors caught at load rather than at
connect. `TLS_HANDSHAKE_FAILED` has its first raiser.

And one more defect, found while capturing the evidence rather than by a
failing test: both refusals were coming back as **`CONNECT_TIMEOUT`**. The
handshake fails inside an asyncio callback, so the `ssl.SSLError` arrived as
the reason the session was lost and was classified as an ordinary connection
failure. The assertion accepted either code, so nothing complained. A caller
told `CONNECT_TIMEOUT` retries, and a certificate does not improve on retry.
Classification is now on the exception's type, and both tests assert the exact
code and the OpenSSL reason.

What it does not cover: a mainframe that speaks TLS. The peer is
`lab/tls-proxy`. This measures the gateway's half, which was the unverified
half, and `SECURITY.md` lists the remainder as an honest limit rather than
leaving it implied.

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
