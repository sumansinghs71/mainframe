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
