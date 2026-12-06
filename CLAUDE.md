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
2. **`lab/hercules`** — Hercules running MVS 3.8J / TK5. This is the
   integration environment. It needs:
   * Docker, with enough memory for an emulated S/370.
   * A TK5 image the operator has obtained themselves. **This repository
     redistributes no operating-system image.** See
     `docs/testing/HERCULES_LAB.md` for provenance and the exact version.
   * On Apple Silicon, an `amd64` image runs under emulation. If that is not
     available, `make lab-up` says so and stops.

`make test-integration` refuses to run against anything but a real host, and
reports `not executed` when the lab is absent.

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
make lab-up             # Hercules/MVS; fails loudly if it cannot
make lab-health
make lab-smoke
make test-integration   # real host only
make lab-down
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
