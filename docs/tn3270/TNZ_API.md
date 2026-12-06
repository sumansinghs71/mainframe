# The installed TNZ API, as read from the installed package

Pinned version: **tnz 0.6.8**.

This document exists because the adapter was written against the library's
source, not against assumptions about it. Everything below was read out of
`.venv/lib/python3.*/site-packages/tnz/` or observed by running it against
`lab/protocol-server`. Line references are to 0.6.8 and will move; the
behaviour is what matters.

If you are about to add an adapter method, read the corresponding section
first. Do not invent library functions.

---

## Why `tnz.tnz.Tnz` and not `tnz.ati.Ati`

ATI is the library's scripting layer, and its `send()` parses mnemonics:
`[enter]` in a string is a **transmitted Enter**, with `[[` as the escape for
a literal bracket. The whole product rests on text and keys being different
typed inputs, and a layer where a string can become a transaction is the wrong
foundation for that. `Tnz` is the terminal object underneath it: `key_data()`
types characters and nothing else.

The cost is that `Tnz` is lower level — asynchronous connect, two keyboard-lock
flags, a tri-state wait — which is what the rest of this document is about.

---

## Connection

```python
tns = Tnz()
tns.terminal_type = "IBM-3278-2-E"
tns.use_tn3270e = True
tns.lu_name = None
tns.dmaxrow, tns.dmaxcol = 24, 80  # the default (primary) screen
tns.amaxrow, tns.amaxcol = rows, columns  # the alternate screen
tns.encoding = "cp037"
tns.capable_color = False
tns.connect(address, port, secure=..., verifycert=...)
```

**`connect()` returns before the socket exists.** It creates an asyncio task.
A method that connects and then reads the screen gets an empty buffer and a
`seslost` that is not yet set. Connection readiness is therefore a bounded
poll on observables — `seslost`, then `getpeername()` — against a monotonic
deadline, which is what `TnzTerminalAdapter._await_connected` does.

**The module-level `tnz.tnz.connect()` helper has dangerous defaults.** With
`secure` unset it chooses port 992 and TLS, and one path sets
`verifycert=False`. The adapter always passes both arguments explicitly, which
is also why `TlsRequirement` has no "opportunistic" value: there is no
TLS-to-plaintext fallback to express.

**`Tnz` needs an event loop in the calling thread** and drives it with
`run_until_complete`. It must therefore not run inside a *running* loop — the
adapter raises rather than deadlocking — and it installs its own loop per
thread (`_ensure_event_loop`), tracking it in a `threading.local` rather than
calling the deprecated `asyncio.get_event_loop()`.

**Device-type rejection does not come out of `wait()`.** TNZ raises
`TnzError("DEVICE-TYPE request denied")` inside `_data_received`, an asyncio
callback, so the exception never reaches the call site. It arrives as the
`seslost` reason instead, and `_await_connected` recognises `"DEVICE-TYPE"` in
that string to raise `DeviceTypeRejected`.

**`seslost` is either `True` or an `exc_info` triple.** `_lost_reason`
handles both; a bare `str()` of it would produce a traceback tuple in an error
message.

---

## Geometry and the code page

Both are derived from the environment unless pinned:

- `Tnz` reads `SESSION_PS_SIZE` for the alternate screen size and falls back
  to `os.get_terminal_size()`. A server process's geometry would then depend
  on whether it happened to have a tty.
- `Tnz.__init__` switches the code page to `cp310` when the locale looks like
  UTF-8, so EBCDIC translation would differ between a developer's shell and a
  container.

The adapter sets `amaxrow`/`amaxcol` and `encoding` explicitly, and the worker
supervisor also pins `SESSION_PS_SIZE=24x80` in the worker's environment as a
second line of defence.

**`maxrow`/`maxcol` are the *current* screen size**, which is the primary
geometry until the host sends Erase/Write Alternate. An `IBM-3278-3-E` session
starts at 24×80 and only becomes 32×80 when the host switches it. This is why
`read_screen` re-reads the geometry on every read instead of caching what was
requested, and why `TerminalProperties` reports `geometry` and
`alternateGeometry` separately.

---

## Reading the screen

```python
buffer = tns.scrstr(0, 0, rstrip=False)  # flat, fixed width, untrimmed
cursor = tns.curadd  # zero-based buffer address
```

`scrstr()` with its defaults right-trims every row and joins with newlines,
which is unusable for coordinate arithmetic. `rstrip=False` is what keeps the
buffer a flat `rows * columns` string. The adapter refuses a buffer of the
wrong length rather than padding or truncating it: a short read is a bug to
surface, never an empty screen to substitute.

Planes, for anything beyond characters:

| Plane | Holds |
|---|---|
| `plane_dc` | the character data |
| `plane_fa` | field attributes |
| `plane_eh` | extended highlighting |
| `plane_cs` | character set |
| `plane_fg`, `plane_bg` | colour |

`tns.fields()` yields `(address, attribute)` where the address is **the
attribute byte's own address**; the field's data starts one cell later, which
is why every row and column in `_read_fields` is computed from `address + 1`.
A field's extent runs to the next attribute byte, so the length the gateway
enforces is that extent — not however many characters the host happened to
write into it.

Attribute predicates, used rather than reimplemented: `is_protected_attr`,
`is_numeric_attr`, `is_intensified_attr`, `is_displayable_attr`,
`is_modified_attr`, `is_detectable_attr`. `hidden` in the gateway's model is
`not is_displayable_attr(attr)` — a 3270 non-display field, which is a
password field.

---

## The keyboard lock is two flags

```python
locked = bool(tns.pwait) or bool(tns.system_lock_wait)
```

`pwait` is the partition wait condition; `system_lock_wait` is the system
lock. `key_aid()` raises `TnzError` on **either**, so reading one and ignoring
the other reports a keyboard as ready and then fails on the next keypress.
`key_aid()` sets both when it transmits (except for the trigger-action AID).

`Tnz.key_data()` does **not** check either flag. Typing into a locked terminal
quietly edits the local buffer, and none of it ever reaches the host. The
adapter checks the lock itself before every input, which is the difference
between an error and a silent no-op.

A lost session makes the lock state unknowable, not unlocked: `_keyboard_state`
returns `UNKNOWN` when `seslost` is set.

---

## Waiting

`Tnz.wait()` is tri-state, and the values are counter-intuitive:

| Return | Means |
|---|---|
| `None` | data arrived |
| `False` | the timeout fired |
| `True` | the session was lost |

A truthiness check reads "session lost" as success. Nothing in the adapter
tests it for truth; `wait_for_data` matches the three cases explicitly and also
consults `tns.updated`.

There is deliberately **no quiet-period predicate** anywhere in this codebase.
A host that pauses mid-screen looks settled to a "nothing changed for a
second" check and is not. Readiness is always a positive assertion about an
observable: connected, keyboard unlocked, buffer changed, text present,
fingerprint matched, field available — combined with bounded AND/OR against a
monotonic deadline.

---

## Input and transmission

| Intent | Call | Transmits? |
|---|---|---|
| Type characters | `key_data(text)` / `key_ins_data(text)` | no |
| Move the cursor | `set_cursor_position(row, column)` — **one-based** | no |
| Local editing (Tab, Home, EraseEOF, …) | the matching `key_*` method | no |
| Submit (Enter, Clear, PA1–3, PF1–24) | the matching `key_*` method | **yes** |

`press_key` returns `True` only when an AID was transmitted, and that return
value is the ambiguity boundary: once it is `True`, a lost connection, a
deadline or a dead worker is `UNKNOWN_OUTCOME` and not a failure.

A `TnzError` out of an AID method means the library refused *before*
transmitting (it checks the lock itself), so it is reported as
`KEYBOARD_LOCKED` and is not ambiguous. An `OSError` means the socket failed
mid-write, which is ambiguous, and becomes `AmbiguousTransmission`.

`UnicodeEncodeError` from `key_data` means the text has no representation in
the session code page. It is reported as `ENCODING_FAILED` with the offset —
never silently substituted, because altering a value on its way to a terminal
field is worse than refusing it.

`reset_terminal()` clears `pwait` and `system_lock_wait`. That is all a 3270
RESET does: it changes what the *terminal* believes. It does not undo anything
the host did, and it does not make an ambiguous submission unambiguous.

---

## Logging

TNZ installs its own logging configuration the first time a `Tnz` object is
used. With `TNZ_LOGGING` unset it loads the bundled `logging.json`, which puts
a `logging.FileHandler` on the **relative path `tnz.log`** — so any process
that opens a terminal leaves a log file in whatever directory it was started
from, written by the library, unrotated, outside the gateway's logging
configuration and outside its redaction. Two such files were committed to this
repository before this was found.

`TNZ_LOGGING=""` is the library's own way to say "install nothing".
`tnz_adapter` sets it at import, the worker supervisor sets it in the worker's
environment, and `tests/unit/test_worker_protocol.py` asserts that no
`FileHandler` ends up on the `tnz` logger.

At debug level the `tnz` logger emits the datastream, which is screen content.
The worker caps it at `INFO`.

---

## Threading and process model

`Tnz` is not safe to share across threads, and it drives an event loop. The
gateway gives each session its own worker **process** with its own `Tnz`
object, which sidesteps the question rather than relying on an answer to it.
The in-memory `Tnz` object is never serialized, migrated or restored: a dead
worker means the session is `LOST`.

---

## Compatibility matrix

| | Version | Evidence |
|---|---|---|
| tnz | **0.6.8**, pinned in `pyproject.toml` | every claim here read from this version's source |
| Python | 3.12, 3.13 | developed on 3.13.12 |
| TN3270E negotiation | works | `tests/protocol`, against `lab/protocol-server` |
| Plain TN3270 negotiation | works | `tests/protocol` |
| Device types | the 16 in `DEVICE_GEOMETRY` are *requested* correctly | what a host grants is per session, reported after negotiation |
| TLS | **untested** | no TLS handshake has been performed from this code |
| A real host operating system | **untested** | see `docs/testing/TEST_MATRIX.md` |

Raising the pin means re-reading this document against the new source. The
behaviours above are not part of the library's public API and nothing promises
they are stable.
