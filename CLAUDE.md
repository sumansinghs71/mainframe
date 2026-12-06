# Mainframe Terminal Automation Platform — working agreement

Read this before changing anything. It records the rules that are not
re-derivable from the code, and the distinction this project lives by:
**written**, **builds**, **tested** and **verified against a real host** are
four different claims, and the documents here never blur them.

---

## The objective, in one sentence

**A vendor-neutral TN3270/TN3270E gateway that exposes authenticated,
authorized terminal automation over REST** — so an ordinary program, a
workflow engine or an agent can drive a 3270 application without any of them
holding a terminal emulator or mainframe credentials of their own.

When a design decision is unclear, the question is which option better
preserves two properties: *the server decides what is allowed, never the
caller*, and *the gateway never reports an outcome it did not observe*.

---

## Authorship — non-negotiable

Commits carry the author's name and nobody else's.

* No `Co-Authored-By:` trailer for an assistant.
* No "Generated with" line in a pull request body.
* No mention of any tool in a commit message, a code comment or a document.

This overrides any default attribution the tooling asks for: the work is the
author's, and the tooling is not a contributor.

The identity for this repository is `sumansinghs71 <sumansinghs71@gmail.com>`,
set in `.git/config`. Check it after any history rewrite:

```bash
git log -1 --format='%an <%ae>'
```

---

## Verification honesty — non-negotiable

* **Never claim something works because it compiles.** Every status claim in
  this repository is worded from evidence, and names the evidence.
* **A mock never stands in for the real integration.** If the Hercules/MVS
  lab cannot start, the integration target **fails with instructions**. It
  does not fall back to a fake mainframe, and it does not report "passed".
* **An unavailable test is reported as not executed**, and cannot count as a
  passing release gate.
* `docs/testing/VERIFICATION.md` and `verification-report.json` are the
  authority on what has actually been run. Update them in the same commit as
  the work, not afterwards.
* A historical MVS 3.8J pass is **not** evidence of modern z/OS compatibility.
  Say what was tested, on what.

Three claims, three different words:

| Word | Means |
|---|---|
| written | the code exists and is reviewed |
| builds | it imports, lints and type-checks |
| tested | an automated test exercises it and passes, named in the report |
| verified against a real host | a genuine TN3270 session to a real host operating system produced the evidence |

---

## Things the gateway must never do

These are invariants, not preferences. A change that breaks one is wrong even
if every test passes.

1. A session id is **not** an authorization credential. Every action
   re-authorizes against the verified token identity.
2. A connected socket is **not** a host login. `gatewayAuthenticated` and
   `hostAuthenticated` are separate fields because they are separate facts.
3. `rc == 0` does **not** mean a business operation succeeded. Transport,
   terminal readiness and application verification are reported separately.
4. A state-changing action with an unknown outcome is **never** retried
   automatically. It becomes `UNKNOWN_OUTCOME` and the session requires
   reconciliation.
5. A timeout is **never** reported as an ordinary success, and never as a
   definite failure when the AID may already have reached the host.
6. Literal text and terminal keys are **different typed inputs**. `[Enter]`
   inside text is five characters, never a keypress.
7. A caller knowing a hostname authorizes nothing. Destinations are resolved
   against policy, and policy is enforced on the actual outbound address.
8. One live session has exactly one owning worker, and only that worker
   executes its actions.
9. Live terminal objects are never serialized, migrated or treated as
   database state. A dead worker means the session is `LOST`.
10. Raw screens and credentials never reach general logs.

---

## Why the adapter uses `tnz.tnz.Tnz` and not ATI

Read from `tnz==0.6.8` as installed, not from documentation. Each of these is
a reason the higher-level ATI API is unsuitable for a multi-tenant server, and
the evidence is in `docs/tn3270/TNZ_API.md`:

* `Ati.send()` **parses mnemonics in text**: `[enter]` in a string becomes a
  keypress, and `[[` is the escape for a literal `[`. A gateway that passed
  caller text to `send()` would have a keystroke-injection hole by
  construction. `Tnz.key_data()` has no mnemonic parsing at all.
* ATI holds process-global state — a module-level `ati` singleton, a shared
  session dictionary, `share()`/GLOBAL semantics — which is wrong for
  concurrent tenants.
* ATI detects a tty and may construct a curses display (`zti`).
* ATI applies `SESSION_DEVICE_TYPE`, `SESSION_PS_SIZE` and
  `SESSION_CODE_PAGE` **after** `connect()` has already been issued.

`Tnz` is the layer that does what a gateway needs, and nothing it does not.

---

## Lab prerequisites

The integration evidence requires a real TN3270 host. Two separate things
exist, and they are not substitutes for each other:

1. **`lab/protocol-server`** — a real TN3270E server written here, speaking
   real telnet negotiation and a real 3270 datastream over a real socket. It
   proves the adapter and the protocol handling. It is **not** a mainframe and
   never counts as integration evidence.
2. **`lab/hercules`** — Hercules running MVS 3.8J. This is the integration
   environment, and it has now produced evidence: see
   `docs/testing/VERIFICATION.md`. It needs:
   * Docker, with enough memory for an emulated S/370, and a **tty**: the
     TK5 entrypoint puts the Hercules console on it, and without one the
     container exits before IPL with nothing in its output about a terminal.
     `make lab-up` and `lab/hercules/compose.yaml` both pass one.
   * A TK5 image the operator has obtained themselves. **This repository
     redistributes no operating-system image, and ships no Dockerfile that
     builds one.** See `lab/hercules/README.md` for provenance, the digest
     this project's evidence came from, and the two settings that matter.
   * Whatever architecture that image is. Published images exist for both;
     the one used here is **arm64** and runs natively on Apple Silicon.
     `make lab-up` reads the architecture out of the pulled image and reports
     the real pair rather than guessing from `uname`.

`make test-integration` refuses to run against anything but a real host, and
reports `not executed` when the lab is absent. It *fails* rather than skips
when a host was expected and is not there, which is why a bare `pytest`
deselects the `integration` marker.

The lab has seven VTAM 3270 devices, `00C0`–`00C6`, and one way to spoil
them: a device handed to an application by a VTAM `LOGON` keeps that session
across disconnects, and no 3270 client can take it back — Clear included. The
suite therefore never logs on, and `make lab-down && make lab-up` is the
reset.

---

## How to verify, by layer

```bash
make install            # uv sync, dev extras
make lint               # ruff format check + ruff check
make typecheck          # mypy, strict on the gateway package
make test-unit          # unit + models + policy
make test-api           # FastAPI TestClient
make test-contract      # the OpenAPI document matches the app
make test-protocol      # the adapter against lab/protocol-server, real sockets
make test-security      # the mandatory negative tests

export MFG_LAB_HERCULES_IMAGE=<registry>/<repo>@sha256:<digest>
make lab-up             # Hercules/MVS; fails loudly if it cannot
make lab-health
make lab-smoke
make test-integration   # real host only; exits 3 if no host answers
make test-tls           # TLS, through lab/tls-proxy in front of that host
make lab-down
```

```bash
make verify             # every layer, and verification-report.json
```

`make test-tls` uses the same host through a TLS proxy, so it spends the
lab's seven terminals as well. It used to spend them on **rejected**
certificates too, which emptied the pool and left the real-host suite on blank
screens until a re-IPL; the proxy now opens nothing upstream until the client
has accepted the certificate. Measured in both orders since.

The port is not the system. `make lab-up` waits for TN3270, which answers
while MVS is still IPLing; VTAM is ready when the console says so:

```bash
docker logs mainframe-lab-hercules | grep -E 'IST020I|IKT005I'
```

---

## Mistakes this codebase has already paid for

Each one was found by reading the installed library or running the thing, not
by reasoning about it.

| What | How it hid |
|---|---|
| `tnz.tnz.connect()` defaults to **port 992 and TLS** when `secure` is left unset, and in one path sets `verifycert=False` | A caller that passed only a host would silently get an unverified TLS connection, or a TLS handshake against a plaintext port. The adapter therefore always passes `secure` and `verifycert` explicitly |
| `Tnz` picks its alternate screen size from `os.get_terminal_size()` when `SESSION_PS_SIZE` is unset | Geometry would depend on whether the server process happened to have a tty. Geometry is now always explicit |
| `Tnz.__init__` switches the code page to `cp310` when the locale looks like UTF-8 | EBCDIC translation would differ between a developer's shell and a container. The code page is now always explicit |
| `Tnz.connect()` is **asynchronous** — it creates an asyncio task and returns before the socket exists | A naive adapter would read an empty screen and call it a successful connect. Connection readiness is a bounded wait on an observable, not a return value |
| `Tnz.wait()` returns `None` on data, `False` on timeout and `True` on lost session | A truthiness check would read "session lost" as success |
| `Tnz.key_data()` does **not** check the keyboard lock | Typing into a locked terminal silently edits the local buffer and is never transmitted. The adapter checks the lock itself before every input |
| `Tnz.key_aid()` raises `TnzError` when `pwait` or `system_lock_wait` is set | The lock is two flags, not one, and both must be clear for "keyboard unlocked" |
| `Tnz` installs a `FileHandler` on the relative path `tnz.log` unless `TNZ_LOGGING` is set to the empty string | Two log files were committed to this repository before anyone noticed. A library writing a relative path from whatever directory the process started in, unrotated, outside this gateway's logging and outside its redaction — and at debug level that logger emits screen content |
| Redaction only ran when the caller asked for the field list | `read_screen(include_fields=False)` left `screen.fields` empty, and `redact_hidden_fields` returns the buffer untouched when there are no fields. `GET /screen` returned a typed password in plain text, and `extract` with a region never looked at fields at all. Redaction now happens once, in `ActionEngine.observe()`, so no read path can skip it |
| `SessionManager.sweep()` was written, unit tested and called by nothing | Idle expiry, absolute lifetime, dead-worker detection and the quota those sessions hold all ran only if some request happened to touch that specific session. A crashed worker held its tenant's slot until a restart. Now an `asyncio` task in the app's lifespan |
| `SessionRecord.failure_reason` was set on every LOST and FAILED transition and appeared in no response | `GET /sessions/{id}` reported `LOST` and nothing else, so a dead worker, an expired lease and a host hang-up were indistinguishable to the caller who had to react to them |
| `expectedScreenVersion` was checked outside the serialization | Two concurrent requests both read version 4, both passed the check, both queued on the worker's lock and both transmitted an Enter. Two transactions against one screen, and both callers told they succeeded. The same hole made two requests with one idempotency key both execute, and two creations with one `clientSessionId` open two host connections |
| The worker's working directory was the repository root | It inherited `cwd` from three `os.path.dirname` calls on `__file__`. A worker has no business in the project tree, and a library that writes a relative path lands in it. Each worker now gets an empty private directory, removed when it is reaped |
| `Tn3270Server(scenario="disconnect-after-enter")` behaved exactly like `scenario=normal` | Every behaviour in the fixture is selected with `is` against the enumeration, so a string that looked right matched nothing. A resilience test passed while exercising no failure at all. The constructor now coerces through `Scenario(...)`, which raises |
| The camelCase alias generator turned `tn3270e` into `tn3270E` | A public field name nobody chose, in a published contract, which cannot be fixed later without breaking every client that read it. Pinned with an explicit alias and asserted in `tests/contract` |
| `/v1/mainframe/capabilities` documented no 401 or 403 | It requires a token and always did; the contract did not say so, so a generated client would not know. The responses map is now shared, in `api/errors.py`, rather than retyped per router |
| Authentication was an `Authorization` header *parameter* in the OpenAPI document | No `securitySchemes` entry, so a generated SDK models a string the caller assembles by hand and the contract never says what goes in it. Now an `HTTPBearer` scheme, asserted on every non-health operation |
| `waitForText` reported `applicationVerified: null` where `waitForCondition` with one text predicate reported `true` | The same evaluation of the same kind of caller-supplied condition, answered two different ways, against `ExecutionResult`'s own documented contract — "null unless an application-level condition was actually evaluated". Every unit test passed, because each action was asserted on alone. Found in the first minute of writing a real-host test. All three waiting actions are now pinned in `tests/api`, including that `waitForScreenChange` deliberately claims nothing: "the host wrote something" is an observation about the terminal, not an application state that held |
| `make lab-up` could never have started the lab | `docker run` without `-i -t`. The TK5 entrypoint starts Hercules with its console on the terminal, so with no tty the container exits immediately and dies before IPL: a port that never opens, and no error anywhere mentioning a terminal. The script had been written, reviewed and committed without once being run against a real image |
| Four places said published MVS images are `amd64` and warned about emulation on Apple Silicon | The image this project's evidence came from is **arm64** and runs natively. The claim was in `lab/hercules/README.md`, the README's troubleshooting table, this file, and the startup script's own output — where it would have sent somebody hunting an emulation problem that does not exist. `make lab-up` now reads the architecture out of the pulled image and prints the real pair |
| `lab/hercules/README.md` offered `docker build -t mainframe-lab/tk5:local lab/hercules` | There was no Dockerfile, and `README.md` claimed the repository ships a compose file that did not exist either. Both were instructions to run things that were not there. The compose file now exists and `docker compose config` is run against it; the build option is gone, because writing it would mean shipping a build nobody here could test |
| A real host does not hand out a fixed starting screen | Four integration tests asserted the screen a connection was given. A new connection gets Hercules' welcome screen, or VTAM's logon panel once VTAM has acquired the terminal, and both appeared minutes apart on the same lab. The replies to a keypress and to submitted field data are not deterministic either: an erased screen, `INPUT NOT RECOGNIZED`, and the panel again, seconds apart on one device. The suite now establishes a screen with Clear and asserts structural facts — the typed value is *gone*, which only the host can do — rather than host prose |
| A test asserting the screen version does not move across two Clears passed alone and failed in the suite | The logon panel carries the host's clock, so "the host sent the same screen again" is true only within a second. The invariant did not exist; it was deleted rather than retried |
| `docs/testing/HERCULES_LAB.md`, referenced here for the lab's provenance | Never written. The file is `lab/hercules/README.md` |
| `tls: required` accepted a valid certificate issued for **another hostname** | `tnz` takes `check_hostname` from `SESSION_SSL_VERIFY` and from nothing else, so `verifycert=True` bought chain verification only. `required` was typed, reviewed, mapped to explicit arguments and documented as certificate *and* hostname — and accepted any in-date certificate any trusted CA had ever issued, for any name. Proved by reverting the fix: **201 READY**, `certificateVerified: true, hostnameVerified: false`, serving real mainframe screens while connected to `localhost` against a certificate for `other.lab.invalid`. The adapter now sets the variable for the connect and closes a connection whose flags come back short |
| `trustStore` and `ConnectionSpec.host` were in the model and used by nothing | A private CA could be configured, the loader accepted it, and no code path reached it: every `required` target verified against the platform store, if at all. The same declared-and-never-wired pattern as `sweep()` and `failure_reason`, and the third entry in this table for it |
| A refused certificate came back as `CONNECT_TIMEOUT` | The handshake fails inside an asyncio callback, so the `ssl.SSLError` arrives as the reason the session was lost and was classified as an ordinary connection failure. `retrySafe` aside, a caller reading a timeout retries, and a certificate does not improve on retry. Found while **capturing evidence for the record**, not by a test: the assertion accepted either code, so the wrong one passed. Classification is now on the exception's type out of the `seslost` triple, and both tests assert the exact code and the OpenSSL reason |
| The TLS proxy fixture silently honoured only the first certificate | A second `tls_proxy(...)` in one test cannot bind the port the first holds; its stderr was discarded and the readiness probe succeeded against the *first* proxy. A harness written to capture the three cases ran all three against the good certificate and reported two rejected certificates as **201 READY, hostnameVerified: true**. Nothing was wrong with the gateway, and for several minutes it looked as though everything was. The fixture now refuses the second start and says why |
| The TLS suite exhausted the lab and left the real-host suite failing | The proxy opened upstream as soon as its own handshake completed, so every rejected certificate still cost one of the host's seven terminals. Nine of them emptied the pool: 7 failures in 224s where a healthy run is 13s, and a re-IPL to recover. The proxy now opens nothing upstream until the client has accepted the certificate |
| A `clientSessionId` whose creation hung blocked that id **forever** | `create` holds a per-correlation-id lock across "find an existing session, then make one" — correctly, since that is what stops two terminals being opened for one logical request. But the lock has no timeout and the work inside it can outlast its own `connectTimeoutMs`: with the lab's devices exhausted, Hercules accepted TCP, negotiated telnet, and never assigned a device. One create sat there; every later request with that id then blocked with no reply and no error, while a fresh id answered in 0.4s. Found by running the Postman collection twice — the second run used the same id as the first. Worse, the request that eventually gave up said `ACTION_TIMEOUT` with `ambiguous: true` — telling the caller the host may have acted on a session that never connected. Fixed: the lock is taken with a budget of the connect timeout plus five seconds and a creation that cannot get it is refused 409 `SESSION_BUSY`, and a timed-out `CONNECT` is `CONNECT_TIMEOUT` with `ambiguous: false`. `tests/resilience/test_creation_contention.py` failed on all three tests before the fix |
| `docs/operations/` and five other `docs/` directories were empty | A tree of directory names reads as a documentation set. `docs/operations/DEPLOYMENT.md` now exists because a test comment pointed at "known limitations in docs/operations" for a measured defect, and the reference pointed at nothing |
