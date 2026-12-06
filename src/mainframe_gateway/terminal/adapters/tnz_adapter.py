"""Terminal adapter over IBM TNZ 0.6.8.

Written against the installed package, not its documentation. Every
non-obvious decision below has a reason that came from reading
``tnz/tnz.py``, and the reasons are recorded in ``docs/tn3270/TNZ_API.md``
so that a TNZ upgrade has something to check against.

The four that matter most:

1. ``Tnz.connect()`` does not connect. It creates an asyncio task and
   returns. There is no return code and no exception for "connection
   refused" at that point. Connection readiness is therefore a bounded wait
   on an observable, and the observable is ``getpeername()``/``seslost``.

2. ``Tnz.wait()`` returns ``None`` when host data arrived, ``False`` on
   timeout and ``True`` when the session was lost. A truthiness test on that
   reads "lost" as "fine", so this module never writes ``if tns.wait(...)``.

3. The keyboard lock is two flags, ``pwait`` and ``system_lock_wait``, and
   both must be clear. ``key_aid()`` raises ``TnzError`` when either is set,
   but ``key_data()`` does not check at all -- typing into a locked terminal
   silently edits the local buffer and transmits nothing. So this module
   checks the lock itself before every input.

4. Geometry and code page must be set before ``connect()``, and must be set
   explicitly. Left alone, ``Tnz`` derives its alternate screen size from
   ``os.get_terminal_size()`` and switches its code page to ``cp310`` when the
   locale looks like UTF-8 -- so the same request would produce different
   EBCDIC translation in a container than on a developer's terminal.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import os
import ssl
import threading
import time
from typing import TYPE_CHECKING, Any, Final

from mainframe_gateway.models.keys import SUBMITTING_KEYS, TerminalKey
from mainframe_gateway.models.screens import (
    ConnectionState,
    FieldAttributes,
    Geometry,
    KeyboardState,
    TerminalProperties,
)
from mainframe_gateway.terminal.adapters.base import (
    AmbiguousTransmission,
    ConnectionFailed,
    ConnectionLost,
    ConnectionSpec,
    ConnectionStatus,
    DeviceTypeRejected,
    EncodingFailed,
    GeometryUnsupported,
    KeyboardLocked,
    RawScreen,
    TerminalAdapterError,
    TlsHandshakeFailed,
    TlsRequirement,
    TlsRequirementNotMet,
    WaitOutcome,
    WaitResult,
)

if TYPE_CHECKING:  # pragma: no cover - import for typing only
    from collections.abc import Iterator

    from tnz.tnz import Tnz


#: Device types this adapter will request, with the geometry each implies.
#: A type is listed here only because TNZ will put the string on the wire and
#: this adapter knows what geometry to configure for it. Whether a given host
#: accepts one is a separate fact, discovered during negotiation and reported
#: by :meth:`TnzTerminalAdapter.get_terminal_properties`.
# TNZ installs its own logging configuration the first time a Tnz object is
# used: its bundled logging.json puts a logging.FileHandler on the relative
# path "tnz.log", so a process that merely opened a terminal leaves a log file
# in whatever directory it was started from -- written by the library, with no
# rotation, outside this gateway's logging configuration and outside its
# redaction. The empty string is the library's own way to say "install
# nothing"; the gateway's own handlers then carry everything the "tnz" logger
# emits. Set at import, because the library reads it lazily and only once.
os.environ.setdefault("TNZ_LOGGING", "")

DEVICE_GEOMETRY: Final[dict[str, tuple[int, int]]] = {
    "IBM-3278-2": (24, 80),
    "IBM-3278-2-E": (24, 80),
    "IBM-3278-3": (32, 80),
    "IBM-3278-3-E": (32, 80),
    "IBM-3278-4": (43, 80),
    "IBM-3278-4-E": (43, 80),
    "IBM-3278-5": (27, 132),
    "IBM-3278-5-E": (27, 132),
    "IBM-3279-2": (24, 80),
    "IBM-3279-2-E": (24, 80),
    "IBM-3279-3": (32, 80),
    "IBM-3279-3-E": (32, 80),
    "IBM-3279-4": (43, 80),
    "IBM-3279-4-E": (43, 80),
    "IBM-3279-5": (27, 132),
    "IBM-3279-5-E": (27, 132),
}

#: The largest buffer this deployment will work with, as a guard against a
#: negotiated geometry producing arithmetic nobody tested. 3270 buffer
#: addresses are 14-bit, so 16383 is the protocol's own ceiling.
MAX_BUFFER_CELLS: Final[int] = 16_383

#: ``getpeername()`` returns this sentinel pair when there is no transport.
#: Reading the private ``_transport`` would be the alternative; the sentinel
#: is public and stable across the 0.6 line.
_NO_PEER: Final[tuple[str, str]] = ("?", "?")

_LOCAL_KEY_METHODS: Final[dict[TerminalKey, str]] = {
    TerminalKey.TAB: "key_tab",
    TerminalKey.BACKTAB: "key_backtab",
    TerminalKey.HOME: "key_home",
    TerminalKey.NEWLINE: "key_newline",
    TerminalKey.ERASE_EOF: "key_eraseeof",
    TerminalKey.ERASE_INPUT: "key_eraseinput",
    TerminalKey.CURSOR_UP: "key_curup",
    TerminalKey.CURSOR_DOWN: "key_curdown",
    TerminalKey.CURSOR_LEFT: "key_curleft",
    TerminalKey.CURSOR_RIGHT: "key_curright",
}

_AID_KEY_METHODS: Final[dict[TerminalKey, str]] = {
    TerminalKey.ENTER: "enter",
    TerminalKey.CLEAR: "clear",
    TerminalKey.ATTN: "attn",
    TerminalKey.PA1: "pa1",
    TerminalKey.PA2: "pa2",
    TerminalKey.PA3: "pa3",
    **{TerminalKey(f"PF{n}"): f"pf{n}" for n in range(1, 25)},
}


def _monotonic_deadline(timeout_ms: int) -> float:
    """A deadline on the monotonic clock.

    Wall-clock arithmetic for timeouts means an NTP step can make a wait
    return early or hang; every deadline in this module is monotonic.
    """
    return time.monotonic() + timeout_ms / 1000.0


class TnzTerminalAdapter:
    """One TN3270/TN3270E connection, owned by one worker process."""

    def __init__(self, *, poll_interval_ms: int = 50) -> None:
        self._tnz: Tnz | None = None
        self._spec: ConnectionSpec | None = None
        self._poll_interval = max(poll_interval_ms, 10) / 1000.0
        self._requested_device_type: str = ""
        self._lost_reason: str | None = None

    # ------------------------------------------------------------------ setup

    @property
    def supported_device_types(self) -> tuple[str, ...]:
        return tuple(sorted(DEVICE_GEOMETRY))

    @staticmethod
    def geometry_for(device_type: str) -> Geometry:
        """Geometry implied by a device type, or a raise.

        A device type this adapter does not know is refused here rather than
        passed through with a guessed 24x80, which would corrupt every
        coordinate operation on a wider screen.
        """
        try:
            rows, columns = DEVICE_GEOMETRY[device_type.upper()]
        except KeyError as exc:
            raise TerminalAdapterError(
                f"device type {device_type!r} is not one this adapter supports; "
                f"supported: {', '.join(sorted(DEVICE_GEOMETRY))}"
            ) from exc
        return Geometry(rows=rows, columns=columns)

    # ------------------------------------------------------------- connection

    def connect(self, spec: ConnectionSpec, *, timeout_ms: int) -> ConnectionStatus:
        """Open the connection and wait, bounded, for it to be real.

        Order matters. Terminal type, TN3270E, LU name, geometry and code page
        are all applied to the object *before* ``connect()``, because TNZ sends
        the terminal type during negotiation and negotiation begins as soon as
        the task runs. The higher-level ATI API applies them afterwards, which
        is one of the reasons this adapter does not use it.
        """
        if self._tnz is not None:
            raise TerminalAdapterError("adapter already holds a connection")

        from tnz.tnz import Tnz, TnzError  # imported late: one import site

        _ensure_event_loop()

        if spec.geometry.buffer_size > MAX_BUFFER_CELLS:
            raise GeometryUnsupported(
                f"{spec.geometry.rows}x{spec.geometry.columns} is "
                f"{spec.geometry.buffer_size} cells, past the 14-bit 3270 "
                f"addressing limit of {MAX_BUFFER_CELLS}"
            )

        tns = Tnz(name=f"mfg-{id(self):x}")
        self._requested_device_type = spec.device_type

        tns.terminal_type = spec.device_type
        tns.use_tn3270e = spec.use_tn3270e
        if spec.lu_name:
            tns.lu_name = spec.lu_name

        # Pin geometry. Both the default and the alternate size are set, so
        # nothing is inherited from os.get_terminal_size().
        tns.dmaxrow, tns.dmaxcol = 24, 80
        tns.amaxrow, tns.amaxcol = spec.geometry.rows, spec.geometry.columns

        # Pin the code page. Setting this raises LookupError for an unknown
        # codec, which is the right moment to find out.
        try:
            tns.encoding = spec.code_page
        except (LookupError, ValueError) as exc:
            raise EncodingFailed(f"code page {spec.code_page!r} is unusable: {exc}") from exc

        # TNZ would otherwise claim colour capability from a tty, and may try
        # to build a curses view. Neither belongs in a server process.
        tns.capable_color = False

        secure, verifycert = _tls_arguments(spec.tls)
        self._tnz = tns
        self._spec = spec
        self._lost_reason = None

        # Plaintext connects to the checked literal; TLS connects to the name,
        # because hostname verification needs one and the library hands the
        # same string to the socket and to the handshake. ConnectionSpec's
        # docstring has the argument for why that is the stronger of the two.
        destination = spec.host if secure else spec.address

        try:
            # Always explicit. The library's own defaults would reach for port
            # 992 and TLS when secure is left unset, and in one path disable
            # certificate verification while doing so.
            with _tls_environment(spec.tls, spec.trust_store):
                tns.connect(
                    destination,
                    spec.port,
                    secure=secure,
                    verifycert=verifycert,
                )
        except TnzError as exc:
            self._tnz = None
            raise ConnectionFailed(f"connect rejected immediately: {exc}") from exc

        status = self._await_connected(timeout_ms=timeout_ms)
        self._enforce_tls(spec, status)
        return status

    def _enforce_tls(self, spec: ConnectionSpec, status: ConnectionStatus) -> None:
        """Refuse a connection that did not verify what was required.

        Asking the library for verification is not the same as getting it, and
        the gap is not hypothetical: ``verifycert=True`` leaves
        ``check_hostname`` false unless an environment variable says
        otherwise, so a requirement documented as certificate **and hostname**
        verification would quietly accept any certificate a trusted CA had
        ever issued for any name.

        So the requirement is checked against what the handshake reports, and
        a shortfall closes the connection. This is the same rule the rest of
        the gateway follows for ``tn3270e``: report and act on what was
        negotiated, never on what was asked for.
        """
        if spec.tls is not TlsRequirement.REQUIRED:
            return
        if status.state is not ConnectionState.CONNECTED:
            return

        missing = [
            name
            for name, verified in (
                ("the certificate", status.certificate_verified),
                ("the hostname", status.hostname_verified),
            )
            if not verified
        ]
        if not missing:
            return

        self.disconnect()
        raise TlsRequirementNotMet(
            f"this target requires TLS with certificate and hostname verification, "
            f"and the handshake with {spec.host}:{spec.port} did not verify "
            f"{' or '.join(missing)}. The connection has been closed rather than "
            f"used; nothing here falls back to a weaker mode."
        )

    def _await_connected(self, *, timeout_ms: int) -> ConnectionStatus:
        """Bounded wait for a socket that actually exists.

        ``connect()`` returned before anything happened, so the only honest
        way to report a connection is to watch an observable until a deadline.
        A refused connection shows up here as ``seslost``. So does a
        DEVICE-TYPE REJECT: the library raises while processing received data,
        inside an asyncio callback, so the exception never reaches this call
        site and has to be recognised from the lost-session reason instead.
        """
        from tnz.tnz import TnzError

        tns = self._require_tnz()
        deadline = _monotonic_deadline(timeout_ms)

        while True:
            if tns.seslost:
                reason = _lost_reason(tns.seslost)
                self._lost_reason = reason
                self._abandon()
                # A rejected device type surfaces here, not out of wait(). The
                # library raises TnzError while processing received data, which
                # happens inside an asyncio callback, so it reaches us as the
                # reason the session was lost rather than as an exception at
                # the call site. Measured against lab/protocol-server's
                # device-reject scenario.
                if "DEVICE-TYPE" in reason:
                    raise DeviceTypeRejected(
                        f"host refused device type {self._requested_device_type!r}: {reason}"
                    )
                # A refused certificate arrives the same way, and must not be
                # reported as a timeout: nothing about it is worth retrying,
                # and a caller told CONNECT_TIMEOUT will retry. Recognised
                # from the exception object, not from the text of it.
                if isinstance(_lost_exception(tns.seslost), ssl.SSLError):
                    raise TlsHandshakeFailed(f"TLS handshake failed: {reason}")
                raise ConnectionFailed(f"connection failed: {reason}")

            if tns.getpeername() != _NO_PEER:
                break

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._abandon()
                raise ConnectionFailed(
                    f"no connection to {self._describe_target()} within {timeout_ms} ms"
                )
            try:
                tns.wait(timeout=min(self._poll_interval, remaining))
            except TnzError as exc:
                self._abandon()
                if "DEVICE-TYPE" in str(exc):
                    raise DeviceTypeRejected(
                        f"host refused device type {self._requested_device_type!r}: {exc}"
                    ) from exc
                raise ConnectionFailed(f"negotiation failed: {exc}") from exc

        self._validate_negotiated_geometry()
        return self.get_connection_state()

    def _validate_negotiated_geometry(self) -> None:
        """Check the geometry the terminal ended up with before trusting it."""
        tns = self._require_tnz()
        rows, cols = int(tns.maxrow), int(tns.maxcol)
        if rows < 1 or cols < 1 or rows * cols > MAX_BUFFER_CELLS:
            raise GeometryUnsupported(
                f"negotiated geometry {rows}x{cols} is not usable; refusing to run "
                "coordinate arithmetic against it"
            )
        if rows * cols != len(tns.plane_dc):
            raise GeometryUnsupported(
                f"negotiated geometry {rows}x{cols} does not match the "
                f"{len(tns.plane_dc)}-cell character buffer; the terminal is "
                "in a state this adapter will not read from"
            )

    def disconnect(self) -> None:
        """Close the connection. Always safe to call, never raises."""
        tns = self._tnz
        self._tnz = None
        self._spec = None
        if tns is None:
            return
        try:
            tns.shutdown()
        except Exception:
            # Nothing further to try: the point is that no handle is left open.
            with contextlib.suppress(Exception):
                tns.close()

    def _abandon(self) -> None:
        """Release the connection after a failed setup, keeping the error."""
        tns = self._tnz
        self._tnz = None
        self._spec = None
        if tns is not None:
            with contextlib.suppress(Exception):
                tns.shutdown()

    def get_connection_state(self) -> ConnectionStatus:
        tns = self._tnz
        if tns is None:
            return ConnectionStatus(
                state=ConnectionState.DISCONNECTED, lost_reason=self._lost_reason
            )
        if tns.seslost:
            self._lost_reason = _lost_reason(tns.seslost)
            return ConnectionStatus(state=ConnectionState.LOST, lost_reason=self._lost_reason)

        peer = tns.getpeername()
        if peer == _NO_PEER:
            return ConnectionStatus(state=ConnectionState.CONNECTING)

        return ConnectionStatus(
            state=ConnectionState.CONNECTED,
            secure=bool(tns.secure),
            certificate_verified=bool(tns.cert_verified),
            hostname_verified=bool(tns.host_verified),
            peer=(str(peer[0]), str(peer[1])),
        )

    def get_terminal_properties(self) -> TerminalProperties:
        """What was negotiated, next to what was asked for.

        ``tn3270e`` is read from the connection, not from the request: asking
        for a ``-E`` device type and getting plain TN3270 is a normal outcome
        and the caller has to be able to see it.
        """
        tns = self._require_tnz()
        spec = self._spec
        assert spec is not None  # noqa: S101 - set together with _tnz
        status = self.get_connection_state()
        return TerminalProperties(
            device_type=str(tns.terminal_type),
            requested_device_type=self._requested_device_type,
            tn3270e=bool(tns.tn3270e),
            geometry=Geometry(rows=int(tns.maxrow), columns=int(tns.maxcol)),
            alternate_geometry=Geometry(rows=int(tns.amaxrow), columns=int(tns.amaxcol)),
            code_page=str(tns.encoding),
            secure=status.secure,
            certificate_verified=status.certificate_verified,
            hostname_verified=status.hostname_verified,
            lu_name=spec.lu_name,
        )

    # ----------------------------------------------------------------- reading

    def read_screen(
        self, *, include_fields: bool = False, include_rendering: bool = False
    ) -> RawScreen:
        """Read the whole buffer, untrimmed.

        ``scrstr(0, 0, rstrip=False)`` is the untrimmed form. The default,
        ``scrstr()``, right-trims every row and joins with newlines, which is
        unusable for coordinate arithmetic; passing ``rstrip=False``
        explicitly is what keeps the buffer a flat fixed-width string.

        A read never substitutes an empty screen for a failure. If the session
        is lost, this raises.
        """
        tns = self._require_tnz()
        if tns.seslost:
            self._lost_reason = _lost_reason(tns.seslost)
            raise ConnectionLost(f"cannot read screen: {self._lost_reason}")

        geometry = Geometry(rows=int(tns.maxrow), columns=int(tns.maxcol))
        buffer = str(tns.scrstr(0, 0, rstrip=False))
        if len(buffer) != geometry.buffer_size:
            raise TerminalAdapterError(
                f"terminal returned {len(buffer)} characters for a "
                f"{geometry.rows}x{geometry.columns} screen; refusing to pad or truncate"
            )

        screen = RawScreen(
            buffer=buffer,
            geometry=geometry,
            cursor_address=int(tns.curadd),
            keyboard=self._keyboard_state(),
            connection=ConnectionState.CONNECTED,
            captured_at=_dt.datetime.now(_dt.UTC),
        )
        # Unconditional, and not controlled by include_fields: the field plane
        # is what identifies non-display (password) fields, so a read without
        # it would hand back a buffer nothing could redact. include_fields
        # decides only whether the field list is *reported* to the caller.
        screen.fields = self._read_fields(geometry)
        if include_rendering:
            screen.rendering = self._read_rendering(geometry)
        return screen

    def read_fields(self, *, editable_only: bool = False) -> list[FieldAttributes]:
        tns = self._require_tnz()
        geometry = Geometry(rows=int(tns.maxrow), columns=int(tns.maxcol))
        fields = self._read_fields(geometry)
        if editable_only:
            return [f for f in fields if not f.protected]
        return fields

    def _read_fields(self, geometry: Geometry) -> list[FieldAttributes]:
        """Walk the field attribute plane.

        ``Tnz.fields()`` yields ``(address, attribute)`` where ``address`` is
        the address *of the attribute byte*. The data starts one cell later,
        which is why every row/column below is computed from ``address + 1``.
        """
        tns = self._require_tnz()
        raw: list[tuple[int, int]] = [(int(addr), int(attr)) for addr, attr in tns.fields()]
        if not raw:
            return []

        size = geometry.buffer_size
        out: list[FieldAttributes] = []
        for index, (addr, attr) in enumerate(raw):
            data_start = (addr + 1) % size
            next_addr = raw[(index + 1) % len(raw)][0]
            length = (next_addr - data_start) % size
            if len(raw) == 1:
                length = size - 1
            row, column = geometry.position(data_start)
            out.append(
                FieldAttributes(
                    row=row,
                    column=column,
                    length=length,
                    protected=bool(tns.is_protected_attr(attr)),
                    numeric=bool(tns.is_numeric_attr(attr)),
                    intensified=bool(tns.is_intensified_attr(attr)),
                    hidden=not bool(tns.is_displayable_attr(attr)),
                    modified=bool(tns.is_modified_attr(attr)),
                    detectable=bool(tns.is_detectable_attr(attr)),
                    attribute_byte=attr,
                )
            )
        return out

    def _read_rendering(self, geometry: Geometry) -> list[tuple[int, int, int, int, int]]:
        """Per-cell colour and highlighting, only for cells that have any.

        Returning every cell of a 24x80 screen as an object is 1920 objects
        for information that is almost entirely zero, so only non-default
        cells are reported.
        """
        tns = self._require_tnz()
        out: list[tuple[int, int, int, int, int]] = []
        for address in range(geometry.buffer_size):
            fg = int(tns.plane_fg[address])
            bg = int(tns.plane_bg[address])
            eh = int(tns.plane_eh[address])
            if not (fg or bg or eh):
                continue
            row, column = geometry.position(address)
            out.append((row, column, fg, bg, eh))
        return out

    # ------------------------------------------------------------------- input

    def _keyboard_state(self) -> KeyboardState:
        """Unlocked only when *both* inhibit flags are clear.

        ``pwait`` is the partition wait condition and ``system_lock_wait`` is
        the system lock. ``key_aid()`` refuses on either, so reading one and
        ignoring the other would report a keyboard as ready and then raise on
        the next keypress.
        """
        tns = self._tnz
        if tns is None:
            return KeyboardState.UNKNOWN
        if tns.seslost:
            return KeyboardState.UNKNOWN
        locked = bool(tns.pwait) or bool(tns.system_lock_wait)
        return KeyboardState.LOCKED if locked else KeyboardState.UNLOCKED

    def send_text(self, text: str, *, insert: bool = False) -> None:
        """Type literal characters at the cursor. Transmits nothing.

        ``text`` is data. ``key_data`` has no mnemonic parsing, so there is no
        string a caller can supply that becomes a keypress -- which is the
        whole reason this adapter uses ``Tnz`` rather than ``Ati.send()``,
        where ``[enter]`` in a string is a transmitted Enter.
        """
        tns = self._require_live()
        if self._keyboard_state() is not KeyboardState.UNLOCKED:
            # key_data() would happily edit the local buffer with the keyboard
            # locked, and none of it would ever reach the host.
            raise KeyboardLocked("terminal keyboard is locked; text was not entered")

        try:
            if insert:
                tns.key_ins_data(text)
            else:
                tns.key_data(text)
        except UnicodeEncodeError as exc:
            raise EncodingFailed(
                f"text cannot be represented in code page {tns.encoding}: "
                f"character at offset {exc.start}"
            ) from exc

    def press_key(self, key: TerminalKey) -> bool:
        """Press one key. Returns True when an AID was transmitted.

        The return value is the ambiguity boundary: once it is True, a failure
        to observe what followed is ``UNKNOWN_OUTCOME`` and not a failure.
        """
        from tnz.tnz import TnzError

        tns = self._require_live()
        if self._keyboard_state() is not KeyboardState.UNLOCKED:
            raise KeyboardLocked(f"terminal keyboard is locked; {key} was not sent")

        if key in _LOCAL_KEY_METHODS:
            getattr(tns, _LOCAL_KEY_METHODS[key])()
            return False

        method = _AID_KEY_METHODS.get(key)
        if method is None:  # pragma: no cover - the enum is exhaustively mapped
            raise TerminalAdapterError(f"key {key} has no transport mapping")

        try:
            getattr(tns, method)()
        except TnzError as exc:
            # key_aid() checks the lock itself and raises before transmitting,
            # so this path has sent nothing: not ambiguous.
            raise KeyboardLocked(f"{key} refused by the terminal: {exc}") from exc
        except OSError as exc:
            # The socket failed mid-write. Whether any of it arrived is exactly
            # what nobody can tell from here.
            raise AmbiguousTransmission(
                f"{key} may have been partially transmitted before the socket failed: {exc}"
            ) from exc

        assert key in SUBMITTING_KEYS  # noqa: S101 - mapping invariant
        return True

    def set_cursor(self, row: int, column: int) -> None:
        """Move the cursor. One-based, which is also TNZ's own convention."""
        tns = self._require_live()
        geometry = Geometry(rows=int(tns.maxrow), columns=int(tns.maxcol))
        geometry.validate_position(row, column)
        tns.set_cursor_position(row, column)

    # ----------------------------------------------------------------- waiting

    def wait_for_data(self, *, timeout_ms: int) -> WaitResult:
        """Block until the host writes, the deadline passes, or the session dies.

        ``Tnz.wait()`` is tri-state and its values are counter-intuitive:
        ``None`` means data arrived, ``False`` means the timeout fired, and
        ``True`` means the session was lost. Nothing here tests it for truth.
        """
        tns = self._require_tnz()
        started = time.monotonic()
        deadline = _monotonic_deadline(timeout_ms)
        while True:
            if tns.seslost:
                self._lost_reason = _lost_reason(tns.seslost)
                return WaitResult(
                    outcome=WaitOutcome.CONNECTION_LOST,
                    screen_changed=False,
                    elapsed_ms=_elapsed_ms(started),
                    detail=self._lost_reason,
                )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return WaitResult(
                    outcome=WaitOutcome.TIMED_OUT,
                    screen_changed=False,
                    elapsed_ms=_elapsed_ms(started),
                    detail=f"no host data within {timeout_ms} ms",
                )

            tns.updated = False
            result = tns.wait(timeout=min(remaining, self._poll_interval))
            if result is None or tns.updated:
                return WaitResult(
                    outcome=WaitOutcome.SATISFIED,
                    screen_changed=True,
                    elapsed_ms=_elapsed_ms(started),
                )
            if result is True:
                self._lost_reason = _lost_reason(tns.seslost) if tns.seslost else "session lost"
                return WaitResult(
                    outcome=WaitOutcome.CONNECTION_LOST,
                    screen_changed=False,
                    elapsed_ms=_elapsed_ms(started),
                    detail=self._lost_reason,
                )
            # result is False: this poll interval expired. Loop to the deadline.

    def wait_for_unlock(self, *, timeout_ms: int) -> WaitResult:
        """Wait until both keyboard inhibit flags clear.

        This is a positive assertion about an observable, not a quiet period.
        A host that pauses in the middle of writing a screen looks settled to
        a "nothing changed for a second" check and is not.
        """
        tns = self._require_tnz()
        started = time.monotonic()
        deadline = _monotonic_deadline(timeout_ms)

        while True:
            state = self._keyboard_state()
            if state is KeyboardState.UNLOCKED:
                return WaitResult(
                    outcome=WaitOutcome.SATISFIED,
                    screen_changed=False,
                    elapsed_ms=_elapsed_ms(started),
                )
            if tns.seslost:
                self._lost_reason = _lost_reason(tns.seslost)
                return WaitResult(
                    outcome=WaitOutcome.CONNECTION_LOST,
                    screen_changed=False,
                    elapsed_ms=_elapsed_ms(started),
                    detail=self._lost_reason,
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return WaitResult(
                    outcome=WaitOutcome.TIMED_OUT,
                    screen_changed=False,
                    elapsed_ms=_elapsed_ms(started),
                    detail=f"keyboard still locked after {timeout_ms} ms",
                )
            tns.wait(timeout=min(remaining, self._poll_interval))

    # ---------------------------------------------------------- administrative

    def reset_terminal(self) -> None:
        """Clear the local inhibit state.

        This resets what the *terminal* believes, which is all a 3270 RESET
        does. It does not undo anything the host did, and it does not make an
        ambiguous submission unambiguous.
        """
        tns = self._require_live()
        tns.pwait = False
        tns.system_lock_wait = False

    # ----------------------------------------------------------------- helpers

    def _require_tnz(self) -> Any:
        if self._tnz is None:
            raise ConnectionLost("no terminal connection")
        return self._tnz

    def _require_live(self) -> Any:
        tns = self._require_tnz()
        if tns.seslost:
            self._lost_reason = _lost_reason(tns.seslost)
            raise ConnectionLost(f"terminal connection lost: {self._lost_reason}")
        return tns

    def _describe_target(self) -> str:
        spec = self._spec
        if spec is None:
            return "the configured target"
        return f"{spec.address}:{spec.port}"


#: The loop this thread installed for TNZ to use. Tracked here so the adapter
#: never has to ask asyncio whether one exists: ``asyncio.get_event_loop()``
#: is deprecated when there is none and raises from 3.14, and the whole point
#: of this helper is the case where there is none.
_THREAD_STATE = threading.local()


def _ensure_event_loop() -> None:
    """Make sure this thread has an event loop before TNZ asks for one.

    ``Tnz`` calls ``asyncio.get_event_loop()`` and drives it with
    ``run_until_complete``. In a worker thread that has never worked
    implicitly, and in the main thread it is deprecated. Installing a loop here
    means the adapter does not depend on how its process or thread was started.

    A *running* loop is a different matter: ``Tnz.wait()`` calls
    ``run_until_complete``, which cannot be re-entered, so being inside one is
    a programming error and is reported as such rather than deadlocking.
    """
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:  # pragma: no cover - would deadlock if it were allowed to proceed
        raise TerminalAdapterError(
            "the terminal adapter must not run inside a running asyncio loop: "
            "Tnz.wait() drives its own loop with run_until_complete"
        )

    loop = getattr(_THREAD_STATE, "loop", None)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        _THREAD_STATE.loop = loop


@contextlib.contextmanager
def _tls_environment(tls: TlsRequirement, trust_store: str | None) -> Iterator[None]:
    """Configure the library's TLS context, which is only configurable by environment.

    ``Tnz`` builds its own ``SSLContext`` inside ``connect()`` and accepts no
    context from a caller, so these two variables are the only way to reach
    it:

    * ``SESSION_SSL_VERIFY`` -- the library sets ``check_hostname`` to
      ``ssl_verify == "hostname"`` and to nothing else. Unset, hostname
      verification is **off** no matter what ``verifycert`` says. This is the
      variable that makes ``TlsRequirement.REQUIRED`` mean what it says.
    * ``SSL_CERT_FILE`` -- read by ``ssl.create_default_context()`` through
      ``load_default_certs()``, which is how a private CA bundle gets in.

    Both are set only for the duration of the ``connect()`` call, which builds
    the context synchronously before it returns, and the previous values are
    put back. A worker process handles exactly one session, so even a leak
    would be contained -- but the adapter is also used in-process by tests,
    where it would not be.

    ``SESSION_SSL_VERIFY`` must not be set globally: with
    ``required-no-verify`` the library would ask for ``check_hostname`` on a
    ``CERT_NONE`` context and the ssl module raises.
    """
    wanted: dict[str, str | None] = {
        "SESSION_SSL_VERIFY": "hostname" if tls is TlsRequirement.REQUIRED else None,
        "SSL_CERT_FILE": trust_store if tls is TlsRequirement.REQUIRED else None,
    }
    previous = {name: os.environ.get(name) for name in wanted}
    try:
        for name, value in wanted.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _tls_arguments(tls: TlsRequirement) -> tuple[bool, bool]:
    """Map a TLS requirement to explicit ``(secure, verifycert)``.

    Both values are always passed to ``Tnz.connect``. Leaving either to the
    library means accepting its defaults, and its module-level ``connect()``
    helper will choose port 992 with ``verifycert=False`` for a caller that
    said nothing.

    Neither value controls hostname verification; ``_tls_environment`` does.
    """
    match tls:
        case TlsRequirement.REQUIRED:
            return True, True
        case TlsRequirement.REQUIRED_NO_VERIFY:
            return True, False
        case TlsRequirement.PLAINTEXT:
            return False, False
    raise TerminalAdapterError(f"unhandled TLS requirement {tls!r}")  # pragma: no cover


def _lost_exception(seslost: object) -> BaseException | None:
    """The exception out of ``Tnz.seslost``, when there is one.

    ``seslost`` is ``True`` or an exc_info triple. Classifying a lost session
    by the exception's type is the difference between a defensible check and
    a substring match on a message that any library release may reword.
    """
    if isinstance(seslost, tuple) and len(seslost) == 3:
        value = seslost[1]
        return value if isinstance(value, BaseException) else None
    return None


def _lost_reason(seslost: object) -> str:
    """Describe ``Tnz.seslost``, which is either ``True`` or an exc_info triple."""
    if seslost is True:
        return "host closed the connection"
    if isinstance(seslost, tuple) and len(seslost) == 3:
        exc = seslost[1]
        return f"{type(exc).__name__}: {exc}" if exc is not None else "connection lost"
    return str(seslost)


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
