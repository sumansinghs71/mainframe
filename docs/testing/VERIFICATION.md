# The verification record

What has been run, against what, on which day. Every output below is pasted
from a terminal; nothing here is reconstructed or illustrative. If a figure
has no run behind it, it is not in this file.

`docs/testing/TEST_MATRIX.md` says what each capability's claim level is.
This file says what produced it.

---

## 2026-12-06 — the first real host

The integration gate, `phase2_real_terminal_execution`, went from **NOT MET**
to **MET** on this date. Before it, no part of this codebase had ever spoken
to a host operating system.

### The system

| | |
|---|---|
| Image | `praths/mvs-tk5` |
| Digest | `sha256:acd4520773523da72705b7d0d32091dd1fa2b525198b792e42c530d2fffc97a8` |
| Image architecture | `linux/arm64` |
| Image published | 2025-03-04, 13 layers, 859 430 005 bytes |
| Entrypoint | `./mvs` |
| Hercules | `4.8.0.11457-SDL-DEV-g23fb544f-modified` |
| Operating system | `MVS 3.8j Level 8505`, TK5 Update 4 |
| Container OS | `Linux-5.15.49-linuxkit`, `aarch64`, MP=4 |
| Development machine | macOS on arm64 (Apple silicon) — **native, no emulation** |
| Reached at | `127.0.0.1:3270`, plaintext, loopback only |
| Python | 3.13.12 |
| tnz | 0.6.8 |

Read off the terminal the host itself drew:

```
 Hercules Version  : 4.8.0.11457-SDL-DEV-g23fb544f-modified
 Host name         : 77222f2f0cda
 Host OS           : Linux-5.15.49-linuxkit #1 SMP PREEMPT Tue Sep 13 07:51:32 U
 Host Architecture : aarch64
 Processors        : MP=4
 LPAR Name         : HERCULES
 Device number     : 0:00C0
...
         The MVS 3.8j             TT         KK    KK                55
       Tur(n)key System           TT         KK     KK               55
                        MVS 3.8j Level 8505
```

And off the operator console:

```
02:50:03 / 3.50.03 STC   18  IST020I  VTAM INITIALIZATION COMPLETE
02:50:03 / 3.50.03 STC   21  IKT005I TCAS IS INITIALIZED
```

### What was negotiated

| | Measured |
|---|---|
| Protocol | plain **TN3270**. TN3270E was requested in one test and **not** granted |
| Device type requested | `IBM-3278-2` (and `IBM-3278-2-E` in the negotiation test) |
| Geometry | 24 × 80, primary and alternate |
| Code page | cp037 |
| TLS | none. This is loopback plaintext, by design, and `terminal.secure` reports `false` |

`tn3270e` is reported as `false` by the gateway, which is the measurement, not
the request echoed back. There is a test whose only purpose is that
distinction.

### The run

```
$ make test-integration

a TN3270 host is answering on 127.0.0.1:3270; running the real-host suite

collecting ... collected 21 items
tests/integration/test_real_host.py::test_a_session_connects_and_negotiates PASSED [  4%]
tests/integration/test_real_host.py::test_tn3270e_is_reported_as_negotiated_not_as_requested PASSED [  9%]
tests/integration/test_real_host.py::test_the_gateway_does_not_claim_a_host_logon PASSED [ 14%]
tests/integration/test_real_host.py::test_the_host_writes_a_real_screen PASSED [ 19%]
tests/integration/test_real_host.py::test_the_starting_screen_is_whichever_of_two_the_host_chose PASSED [ 23%]
tests/integration/test_real_host.py::test_the_host_names_the_device_it_gave_this_session PASSED [ 28%]
tests/integration/test_real_host.py::test_the_cursor_is_where_the_host_put_it PASSED [ 33%]
tests/integration/test_real_host.py::test_reading_twice_does_not_advance_the_version_on_a_quiet_host PASSED [ 38%]
tests/integration/test_real_host.py::test_search_and_extract_agree_on_real_host_text PASSED [ 42%]
tests/integration/test_real_host.py::test_a_coordinate_outside_the_negotiated_geometry_is_refused PASSED [ 47%]
tests/integration/test_real_host.py::test_text_the_host_did_not_write_is_not_found PASSED [ 52%]
tests/integration/test_real_host.py::test_an_aid_carries_field_data_to_the_host_and_the_host_erases_it PASSED [ 57%]
tests/integration/test_real_host.py::test_typing_transmits_nothing_until_a_key_is_pressed PASSED [ 61%]
tests/integration/test_real_host.py::test_waiting_for_text_the_host_wrote_succeeds PASSED [ 66%]
tests/integration/test_real_host.py::test_waiting_for_text_the_host_will_never_write_times_out PASSED [ 71%]
tests/integration/test_real_host.py::test_a_stale_screen_version_is_refused_against_a_real_host PASSED [ 76%]
tests/integration/test_real_host.py::test_a_local_key_transmits_nothing_to_the_host PASSED [ 80%]
tests/integration/test_real_host.py::test_closing_a_session_ends_it PASSED [ 85%]
tests/integration/test_real_host.py::test_sessions_can_be_created_repeatedly_on_the_same_target PASSED [ 90%]
tests/integration/test_real_host.py::test_two_concurrent_sessions_get_their_own_terminals PASSED [ 95%]
tests/integration/test_real_host.py::test_the_session_reports_the_host_it_actually_reached PASSED [100%]

======================== 21 passed, 1 warning in 12.35s ========================
```

Run **five times** against the same running system, four of them
back-to-back without re-IPLing, to establish that the suite is repeatable and
that it leaves the terminals as it found them. The one warning is a
starlette/httpx deprecation, unrelated.

And the whole gate set, with the lab up:

```
$ make verify
  lint         PASSED
  format       PASSED
  typecheck    PASSED
  unit         PASSED
  security     PASSED
  protocol     PASSED
  api          PASSED
  contract     PASSED
  resilience   PASSED
  concurrency  PASSED
  integration  PASSED

wrote /Users/sumansingh/Education/Mainframe/verification-report.json
passed=11 failed=0 notExecuted=0
  gate phase1_foundation: MET
  gate phase2_real_terminal_execution: MET
  gate phase3_security: MET
  gate phase4_reliability_and_state: MET
highest claim supported: verified
```

### What this does not cover

Stated here so that "verified" is not read as more than it is.

| Not covered | Why |
|---|---|
| An application logon | The suite takes no credentials and never signs on. `hostAuthenticated` is false in every assertion |
| TN3270E against a host | This host does not offer it. Covered only against `lab/protocol-server` |
| A non-display (password) field on a host | No screen reached here has one. Redaction against real host data is still fixture-only |
| TLS to a host | No TLS handshake has ever been performed by this code |
| Modern z/OS | MVS 3.8J is a 1981 system. Nothing here speaks to a current release |
| A long-running session past the idle timeout | Not run against the host; the sweep is covered in `tests/resilience` |
| Throughput, latency, concurrency beyond 3 sessions | Not measured. No number will be published that was not measured |

### What the host taught us, which no fixture could

Each of these was found by running against the real system, and each had
already been coded around incorrectly or asserted wrongly first.

1. **The starting screen is not fixed.** A new connection gets Hercules' own
   welcome screen, or VTAM's logon panel once VTAM has acquired the terminal.
   Both appeared within minutes of each other on the same lab.
2. **A device handed to an application never comes back.** One `LOGON
   APPLID(TSO)` left a terminal inside TCAS, and it stayed there across
   disconnects, across Clear, across new sessions. With seven devices, a
   suite that dirties them runs out. The fix is not a smarter reset; it is not
   issuing the `LOGON`.
3. **Clear is a reliable anchor.** From either starting screen it produces the
   logon panel, with one input field at row 23, column 12, length 128, every
   time.
4. **The logon panel carries a clock.** So "the host wrote the same screen
   again" is true only within a second. A test asserting the screen version
   does not move across two Clears passed on its own and failed inside a
   suite — which is how this was found.
5. **VTAM's answer to input it cannot interpret is not deterministic.** An
   erased screen, `INPUT NOT RECOGNIZED`, and the panel again have all been
   observed, seconds apart on the same device. The suite asserts that the
   typed value is *gone* — which only the host can do — and asserts nothing
   about what replaced it.
6. **An unlocked keyboard does not mean the next screen has arrived.**
   Measured directly, and the reason `applicationVerified` stays null after a
   bare keypress rather than being inferred from a successful transmit.
7. **The initial screen arrives during connection, not after it.** A
   `waitForData` issued once the session is READY times out with nothing
   wrong.

### Two defects this run found in the gateway

Both were real, both are fixed in the same commit, and both had passed every
test in the repository.

- **`waitForText` reported `applicationVerified: null`** while
  `waitForCondition` with one text predicate reported `true` — for the same
  evaluation of the same kind of condition, contradicting
  `ExecutionResult`'s own documented contract. `tests/api` now pins what each
  of the three waiting actions may claim, including that
  `waitForScreenChange` deliberately claims nothing.
- **`make lab-up` could not start the lab at all.** The container needs a tty
  (`docker run -i -t`) because the TK5 entrypoint puts the Hercules console on
  it; without one the container exits before IPL, the port never opens, and
  nothing in the output mentions a terminal. The script also now reports the
  real host/image architecture pair instead of asserting that every mainframe
  image is amd64 — which was written in four places and was wrong about the
  image this evidence came from.

---

## 2026-12-06 — TLS to a host, and the container

A second session on the same day, against the same lab. It closed a fifth
release gate, `transport_security_to_the_host`, and it found a defect in the
one thing it set out to test.

### The environment

| | |
|---|---|
| Machine | `macOS-27.2-arm64-arm-64bit-Mach-O`, `arm64` |
| Python | 3.13.12 |
| Docker | 20.10.21 |
| Mainframe | the same `praths/mvs-tk5` container as above, still IPLed |
| TLS peer | `lab/tls-proxy`, on 127.0.0.1:3272, upstream 127.0.0.1:3270 |
| Key material | generated at run time into a pytest temporary directory; never committed |

### The defect, measured

`tls: required` existed in the first commit. It mapped to explicit
`(secure=True, verifycert=True)` arguments and was documented as certificate
**and** hostname verification. IBM's `tnz` sets `check_hostname` from the
`SESSION_SSL_VERIFY` environment variable and from nothing else, and nothing
was setting it.

The fix was reverted and the test rerun, which is how this is a measurement
rather than a reading of the source. Connected to `localhost`, presented a
certificate issued for `other.lab.invalid` by a CA the gateway trusts, the
gateway answered:

```
201 Created
"state": "READY"
"terminal": { "secure": true, "certificateVerified": true, "hostnameVerified": false }
```

and then served real mainframe screens over it. A valid certificate for
another name was accepted, which is most of what a certificate is for.

### What it reports now

With `SESSION_SSL_VERIFY=hostname` and `SSL_CERT_FILE` set for the duration of
the connect, and the connection closed if either flag comes back false:

```json
{
  "status": 201,
  "state": "READY",
  "terminal": {
    "deviceType": "IBM-3278-2", "tn3270e": false,
    "codePage": "cp037",
    "secure": true, "certificateVerified": true, "hostnameVerified": true
  },
  "row17": "        The MVS 3.8j             TT         KK    KK                 55"
}
```

Row 17 is the point: a genuine handshake, and MVS behind it. A `search` for
`The MVS 3.8j` over that connection returns `found: true`.

### The two refusals, as the caller sees them

```json
{
  "code": "TLS_HANDSHAKE_FAILED",
  "message": "TLS handshake failed: SSLCertVerificationError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: Hostname mismatch, certificate is not valid for 'localhost'. (_ssl.c:1032)",
  "retrySafe": false
}
```

```json
{
  "code": "TLS_HANDSHAKE_FAILED",
  "message": "TLS handshake failed: SSLCertVerificationError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate (_ssl.c:1032)",
  "retrySafe": false
}
```

Both are HTTP 502. The whole suite:

```
tests/integration/test_host_tls.py::test_a_tls_session_reaches_the_host_and_reports_what_it_verified PASSED [ 14%]
tests/integration/test_host_tls.py::test_a_valid_certificate_for_the_wrong_name_is_refused PASSED [ 28%]
tests/integration/test_host_tls.py::test_a_certificate_from_an_untrusted_ca_is_refused PASSED [ 42%]
tests/integration/test_host_tls.py::test_the_trust_store_is_what_makes_the_difference PASSED [ 57%]
tests/integration/test_host_tls.py::test_a_plaintext_target_still_connects_to_the_checked_address PASSED [ 71%]
tests/integration/test_host_tls.py::test_a_trust_store_on_a_plaintext_target_is_a_configuration_error PASSED [ 85%]
tests/integration/test_host_tls.py::test_a_trust_store_that_is_not_there_is_a_configuration_error PASSED [100%]
========================= 7 passed, 1 warning in 4.04s =========================
```

### Three defects this session found

**1. A refused certificate was reported as `CONNECT_TIMEOUT`.** Found by
capturing the response bodies for this record rather than by a failing test:
the assertion accepted either code, and the code it was actually getting was
the wrong one. The handshake fails inside an asyncio callback, so the
`ssl.SSLError` never reaches the call site and arrives as the reason the
session was lost — where it was classified as an ordinary connection failure.
A caller told `CONNECT_TIMEOUT` retries; a certificate does not improve on
retry. The adapter now classifies on the exception's **type** out of the
`seslost` triple, `TLS_HANDSHAKE_FAILED` has a raiser for the case that
actually happens, and both negative tests now assert the exact code and the
OpenSSL reason instead of accepting either.

**2. The capture harness proved nothing, convincingly.** The first attempt
called the `tls_proxy` fixture three times in one test. The second process
cannot bind a port the first holds, its stderr was discarded, and the
readiness probe succeeded against the *first* proxy — so all three cases ran
against the good certificate and the harness reported two rejected
certificates as **201 READY, hostnameVerified: true**. Nothing was wrong with
the gateway. The fixture now refuses a second start with a message saying why,
so the next harness cannot make the same claim.

**3. The TLS suite used to wreck the lab.** The proxy opened its upstream
connection as soon as its own handshake completed, so every rejected
certificate still cost the host one of its seven terminals; nine of them
exhausted the pool and left the real-host suite failing on blank screens until
the system was re-IPLed — 7 failures in 224s where a healthy run is 13s. The
proxy now opens nothing upstream until the client has accepted the
certificate. Measured after the change: the TLS suite immediately followed by
the real-host suite, no re-IPL, 21 passed.

### The container, against the real mainframe

```
$ docker build -f deploy/docker/Dockerfile -t mainframe-gateway:dev .
sha256:d069462a4a4f87c7136beb14dc321c48ae9d9af811bd30b74a970a46a78f6097
209 370 602 bytes, linux/arm64
```

A production configuration with no identity, which is the first thing to try:

```
$ docker run --rm -e MFG_ENVIRONMENT=production mainframe-gateway:dev; echo "exit $?"
refusing to start in production with this configuration:
  - oidc_issuer is unset: no token issuer would be verified.
  - oidc_jwks_url is unset: signing keys would have to come from the token itself.
  - oidc_audience is unset: a token minted for any other service would pass.
  - policy_file is unset: there would be no approved destination list, and deny-by-default would have nothing to allow.
  - mode=standalone has a non-durable in-memory registry; use distributed in production.
exit 78
```

Then the compose stack, on 18080 because this machine already had something on
8080:

```
$ curl -s localhost:18080/health/ready
{"status":"ok","mode":"standalone","role":"api+worker","checks":{
 "identity":"development tokens (not for production)",
 "destinationPolicy":"1 approved target(s), policy version compose-v1",
 "workers":"0 running",
 "sessionStore":"in-memory, not durable: a restart loses every session"},
 "version":"0.1.0"}
```

A session from inside the container, reaching the mainframe on the host at
`host.docker.internal`:

```
POST /v1/mainframe/sessions   201
  "sessionId": "ses_gozV_7FSsAUiapDSHPUE2FpLJknVMoEZAzNsbFqn8EE"
  "state": "READY",  "screenVersion": 1
  "terminal": { "deviceType": "IBM-3278-2", "tn3270e": false, "secure": false }
  "idleExpiresAt": "2026-12-06T19:41:49Z"   (12-hour ceiling at 07:31:48Z)
```

The screen it came up on, written by the host:

```
 1 | Hercules Version  : 4.8.0.11457-SDL-DEV-g23fb544f-modified
 7 | Device number     : 0:00C0
17 |        The MVS 3.8j             TT         KK    KK                 55
```

`Clear`, with the screen version the caller had measured — the compose policy
requires `expectedScreenVersion` for `pressKey:Enter`, and supplying it is the
habit either way:

```json
{
  "action": "pressKey",
  "state": "COMPLETED",
  "execution": {"outcome": "SUCCEEDED", "transportConnected": true,
                "terminalReady": true, "transmitted": true, "durationMs": 12},
  "screenVersion": 2,
  "idempotentReplay": false
}
```

And the screen after it — the TK5 logon panel, 137 fields, cursor at the one
input field:

```
screenVersion 2  keyboard UNLOCKED  cursor {'row': 23, 'column': 12}
fingerprint 0232be473fadafd165e5f37467a9f540  fields 137
 1 |Terminal   CUU0C0                                                 Date  06.12.26
21 |                        MVS 3.8j Level 8505
23 |Logon ===>
24 |                                                            RUNNING  TK5
```

Metrics while it was open, and after the close:

```
mfg_sessions_active 1.0
mfg_sessions_by_state{state="READY"} 1.0
mfg_action_seconds_count{action="pressKey",outcome="ok"} 1.0
mfg_worker_start_seconds_count 1.0

mfg_sessions_active 0.0
mfg_sessions_by_state{state="CLOSED"} 1.0
```

And the audit log the container wrote, which is the other half of the claim —
two events per action, and no screen contents in either:

```json
{"event": "action.authorized", "actor": "dev-user", "tenant": "lab", "outcome": "authorized", "session_id": "ses_gozV…", "action_id": "act_798950907f4a426c866e6a50a95b947a", "action": "pressKey", "target_ref": "lab-mvs", "policy_version": "compose-v1", "policy_decision": "allow"}
{"event": "action.executed", "actor": "dev-user", "tenant": "lab", "outcome": "succeeded", "session_id": "ses_gozV…", "action_id": "act_798950907f4a426c866e6a50a95b947a", "action": "pressKey", "target_ref": "lab-mvs", "policy_version": "compose-v1"}
```

### The whole run

```
$ make verify
  lint         PASSED
  format       PASSED
  typecheck    PASSED
  unit         PASSED
  security     PASSED
  protocol     PASSED
  api          PASSED
  contract     PASSED
  resilience   PASSED
  concurrency  PASSED
  integration  PASSED
  host_tls     PASSED

passed=12 failed=0 notExecuted=0
  gate phase1_foundation: MET
  gate phase2_real_terminal_execution: MET
  gate phase3_security: MET
  gate phase4_reliability_and_state: MET
  gate transport_security_to_the_host: MET
highest claim supported: verified
```

244 tests: 78 unit, 25 api, 15 contract, 48 security, 12 resilience, 7
concurrency, 31 protocol, 21 real-host, 7 TLS-to-a-host. Without the lab the
last two report `not_executed`, two gates go back to NOT MET, and the highest
supported claim drops to `tested` — which is what a clone sees, because this
repository ships no mainframe image.

### What this still does not say

- **No mainframe speaking TLS has been reached.** The TLS peer is a proxy.
  The gateway's half is measured; a host's TLS stack is not.
- No application logon, and no non-display field on a real host.
- No Kubernetes. There is no chart, deliberately.
- No penetration test, and no throughput, latency or capacity figure. None is
  published, because none was measured.
