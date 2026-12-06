"""A real TN3270/TN3270E server, for testing the gateway's protocol handling.

**This is not a mainframe and never counts as integration evidence.** It
speaks real telnet negotiation and a real 3270 datastream over a real socket,
which is enough to prove that the adapter negotiates, decodes EBCDIC, reads
the buffer at the right addresses, transmits AIDs and observes the keyboard
lock. It proves nothing about how a host operating system behaves. The
integration gate is ``lab/hercules``, and `make test-integration` refuses to
accept this server in its place.

Its second job is fault injection. A real host will not politely reset the
connection right after an Enter on request, so the scenarios here cover the
failures that are otherwise only reachable by unplugging something.

Run it standalone:

    python lab/protocol-server/tn3270_server.py --port 3270 --scenario normal
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

LOG = logging.getLogger("tn3270-fixture")

# --- telnet ---------------------------------------------------------------
IAC: Final = 0xFF
SE: Final = 0xF0
SB: Final = 0xFA
WILL: Final = 0xFB
WONT: Final = 0xFC
DO: Final = 0xFD
DONT: Final = 0xFE
EOR: Final = 0xEF

OPT_BINARY: Final = 0x00
OPT_EOR: Final = 0x19
OPT_TERMINAL_TYPE: Final = 0x18
OPT_TN3270E: Final = 0x28

TT_IS: Final = 0x00
TT_SEND: Final = 0x01

E_ASSOCIATE: Final = 0x00
E_CONNECT: Final = 0x01
E_DEVICE_TYPE: Final = 0x02
E_FUNCTIONS: Final = 0x03
E_IS: Final = 0x04
E_REASON: Final = 0x05
E_REJECT: Final = 0x06
E_REQUEST: Final = 0x07
E_SEND: Final = 0x08

REASON_INV_DEVICE_TYPE: Final = 0x04

# --- 3270 datastream ------------------------------------------------------
CMD_WRITE: Final = 0xF1
CMD_ERASE_WRITE: Final = 0xF5
CMD_ERASE_WRITE_ALTERNATE: Final = 0x7E

ORDER_SF: Final = 0x1D
ORDER_SBA: Final = 0x11
ORDER_IC: Final = 0x13

WCC_KEYBOARD_RESTORE: Final = 0x02
WCC_RESET_MDT: Final = 0x01

#: Field attribute bytes. Bit meanings verified against the installed
#: library's own predicates: 0x20 protected, 0x10 numeric, 0x0C display mode
#: (0x08 intensified, 0x0C non-display), 0x01 modified.
ATTR_PROTECTED: Final = 0x20
ATTR_PROTECTED_INTENSE: Final = 0x28
ATTR_INPUT: Final = 0x00
ATTR_INPUT_HIDDEN: Final = 0x0C
ATTR_INPUT_NUMERIC: Final = 0x10

#: 6-bit-to-printable translation for buffer addresses and the WCC, from the
#: 3270 Data Stream Programmer's Reference figure D-1. Written out rather than
#: borrowed from the library under test; ``tests/protocol/test_bit6_table.py``
#: asserts it agrees with the library, so a typo here cannot hide.
BIT6: Final[bytes] = bytes(
    [
        0x40,
        0xC1,
        0xC2,
        0xC3,
        0xC4,
        0xC5,
        0xC6,
        0xC7,
        0xC8,
        0xC9,
        0x4A,
        0x4B,
        0x4C,
        0x4D,
        0x4E,
        0x4F,
        0x50,
        0xD1,
        0xD2,
        0xD3,
        0xD4,
        0xD5,
        0xD6,
        0xD7,
        0xD8,
        0xD9,
        0x5A,
        0x5B,
        0x5C,
        0x5D,
        0x5E,
        0x5F,
        0x60,
        0x61,
        0xE2,
        0xE3,
        0xE4,
        0xE5,
        0xE6,
        0xE7,
        0xE8,
        0xE9,
        0x6A,
        0x6B,
        0x6C,
        0x6D,
        0x6E,
        0x6F,
        0xF0,
        0xF1,
        0xF2,
        0xF3,
        0xF4,
        0xF5,
        0xF6,
        0xF7,
        0xF8,
        0xF9,
        0x7A,
        0x7B,
        0x7C,
        0x7D,
        0x7E,
        0x7F,
    ]
)

AID_NONE: Final = 0x60
AID_ENTER: Final = 0x7D
AID_CLEAR: Final = 0x6D
AID_PA1: Final = 0x6C
AID_PF_BASE: Final = {
    0xF1: 1,
    0xF2: 2,
    0xF3: 3,
    0xF4: 4,
    0xF5: 5,
    0xF6: 6,
    0xF7: 7,
    0xF8: 8,
    0xF9: 9,
    0x7A: 10,
    0x7B: 11,
    0x7C: 12,
}


class Scenario(StrEnum):
    """What this server does to the client.

    Each value exists because it is a failure the gateway must handle and
    which a cooperative host will not produce on demand.
    """

    NORMAL = "normal"
    PLAIN_TN3270 = "plain-tn3270"
    DELAYED_RESPONSE = "delayed-response"
    NO_SCREEN_UPDATE = "no-screen-update"
    SUCCESSIVE_UPDATES = "successive-updates"
    PERMANENT_KEYLOCK = "permanent-keylock"
    LATE_UNLOCK = "late-unlock"
    DEVICE_REJECT = "device-reject"
    RESET_ON_CONNECT = "reset-on-connect"
    RESET_AFTER_ENTER = "reset-after-enter"
    DISCONNECT_AFTER_ENTER = "disconnect-after-enter"
    PARTIAL_DATA = "partial-data"
    MALFORMED_NEGOTIATION = "malformed-negotiation"
    SIZE_CHANGE = "size-change"
    SLOW_CONNECT = "slow-connect"
    NEVER_UNLOCK_AT_START = "never-unlock-at-start"


def encode_address(address: int) -> bytes:
    """12-bit buffer address, 6-bit encoded, high byte first."""
    high, low = divmod(address, 64)
    return bytes([BIT6[high & 0x3F], BIT6[low & 0x3F]])


def ebcdic(text: str, code_page: str = "cp037") -> bytes:
    return text.encode(code_page)


@dataclass(slots=True)
class ScreenField:
    """One field to place on a screen, with one-based coordinates."""

    row: int
    column: int
    attribute: int
    text: str = ""
    length: int = 0

    def addressable_length(self, columns: int) -> int:
        return self.length or max(len(self.text), 1)


@dataclass(slots=True)
class ScreenDefinition:
    """A screen the fixture can write, described in ordinary terms."""

    name: str
    rows: int = 24
    columns: int = 80
    fields: list[ScreenField] = field(default_factory=list)
    cursor_row: int = 1
    cursor_column: int = 1
    restore_keyboard: bool = True
    alternate: bool = False

    def datastream(self, code_page: str = "cp037") -> bytes:
        """Build the 3270 command stream for this screen."""
        wcc = WCC_RESET_MDT
        if self.restore_keyboard:
            wcc |= WCC_KEYBOARD_RESTORE

        command = CMD_ERASE_WRITE_ALTERNATE if self.alternate else CMD_ERASE_WRITE
        out = bytearray([command, BIT6[wcc & 0x3F]])

        for fld in self.fields:
            # The attribute byte occupies the cell before the data, so a field
            # declared at column N has its attribute at N-1.
            attr_address = (fld.row - 1) * self.columns + (fld.column - 1) - 1
            if attr_address < 0:
                attr_address = 0
            out += bytes([ORDER_SBA]) + encode_address(attr_address)
            out += bytes([ORDER_SF, BIT6[fld.attribute & 0x3F]])
            if fld.text:
                out += ebcdic(fld.text, code_page)

        cursor = (self.cursor_row - 1) * self.columns + (self.cursor_column - 1)
        out += bytes([ORDER_SBA]) + encode_address(cursor) + bytes([ORDER_IC])
        return bytes(out)


@dataclass(slots=True)
class InboundRecord:
    """A parsed inbound 3270 record."""

    aid: int
    cursor_address: int
    data: dict[int, bytes] = field(default_factory=dict)

    @property
    def key_name(self) -> str:
        if self.aid == AID_ENTER:
            return "Enter"
        if self.aid == AID_CLEAR:
            return "Clear"
        if self.aid == AID_PA1:
            return "PA1"
        if self.aid in AID_PF_BASE:
            return f"PF{AID_PF_BASE[self.aid]}"
        return f"AID-0x{self.aid:02x}"

    def text(self, code_page: str = "cp037") -> str:
        """All modified field data, in buffer order, decoded."""
        return "".join(self.data[address].decode(code_page) for address in sorted(self.data))


def parse_inbound(record: bytes, *, tn3270e: bool) -> InboundRecord | None:
    """Parse one inbound record (header and IAC EOR already stripped)."""
    body = record[5:] if tn3270e and len(record) >= 5 else record
    if not body:
        return None
    aid = body[0]
    if len(body) < 3:
        return InboundRecord(aid=aid, cursor_address=0)
    cursor = _decode_address(body[1:3])
    out = InboundRecord(aid=aid, cursor_address=cursor)

    index = 3
    current: int | None = None
    buf = bytearray()
    while index < len(body):
        byte = body[index]
        if byte == ORDER_SBA and index + 2 < len(body):
            if current is not None:
                out.data[current] = bytes(buf)
            current = _decode_address(body[index + 1 : index + 3])
            buf = bytearray()
            index += 3
            continue
        if current is not None:
            buf.append(byte)
        index += 1
    if current is not None:
        out.data[current] = bytes(buf)
    return out


def _decode_address(pair: bytes) -> int:
    """Reverse the 6-bit address encoding."""
    table = {value: index for index, value in enumerate(BIT6)}
    high = table.get(pair[0], pair[0] & 0x3F)
    low = table.get(pair[1], pair[1] & 0x3F)
    return high * 64 + low


def first_screen(rows: int = 24, columns: int = 80) -> ScreenDefinition:
    """The screen a client sees on connect.

    Deliberately synthetic. It imitates no real product's panel, and the
    strings are chosen to be unambiguous to assert on.
    """
    return ScreenDefinition(
        name="SCREEN-ONE",
        rows=rows,
        columns=columns,
        cursor_row=5,
        cursor_column=20,
        fields=[
            ScreenField(1, 2, ATTR_PROTECTED_INTENSE, "FIXTURE TERMINAL SERVICE"),
            ScreenField(1, 60, ATTR_PROTECTED, "SCREEN ONE"),
            ScreenField(3, 2, ATTR_PROTECTED, "ENTER A VALUE AND PRESS ENTER"),
            ScreenField(5, 2, ATTR_PROTECTED, "VALUE"),
            ScreenField(5, 20, ATTR_INPUT, "", length=16),
            ScreenField(5, 40, ATTR_PROTECTED, "<"),
            ScreenField(7, 2, ATTR_PROTECTED, "SECRET"),
            ScreenField(7, 20, ATTR_INPUT_HIDDEN, "", length=16),
            ScreenField(7, 40, ATTR_PROTECTED, "<"),
            ScreenField(9, 2, ATTR_PROTECTED, "COUNT"),
            ScreenField(9, 20, ATTR_INPUT_NUMERIC, "", length=6),
            ScreenField(9, 40, ATTR_PROTECTED, "<"),
            ScreenField(22, 2, ATTR_PROTECTED, "PF3=EXIT TO SCREEN ONE  PF8=SCREEN THREE"),
            ScreenField(24, 2, ATTR_PROTECTED, "READY"),
        ],
    )


def echo_screen(entered: str, key: str, rows: int = 24, columns: int = 80) -> ScreenDefinition:
    """The screen a client sees after submitting, echoing what arrived.

    The echo is the point: a test that reads ``ECHO ...`` back has proved the
    text left the gateway, crossed a socket, was decoded from EBCDIC by the
    server and re-encoded for the reply. Nothing about that can be faked by a
    gateway that only edited its local buffer.
    """
    shown = entered.strip()[:40] or "(NOTHING)"
    return ScreenDefinition(
        name="SCREEN-TWO",
        rows=rows,
        columns=columns,
        cursor_row=5,
        cursor_column=20,
        fields=[
            ScreenField(1, 2, ATTR_PROTECTED_INTENSE, "FIXTURE TERMINAL SERVICE"),
            ScreenField(1, 60, ATTR_PROTECTED, "SCREEN TWO"),
            ScreenField(3, 2, ATTR_PROTECTED, f"KEY {key}"),
            ScreenField(5, 2, ATTR_PROTECTED, f"ECHO {shown}"),
            ScreenField(7, 2, ATTR_PROTECTED, "TRANSACTION ACCEPTED"),
            ScreenField(22, 2, ATTR_PROTECTED, "PF3=EXIT TO SCREEN ONE"),
            ScreenField(24, 2, ATTR_PROTECTED, "READY"),
        ],
    )


def third_screen(rows: int = 24, columns: int = 80) -> ScreenDefinition:
    return ScreenDefinition(
        name="SCREEN-THREE",
        rows=rows,
        columns=columns,
        cursor_row=4,
        cursor_column=10,
        fields=[
            ScreenField(1, 60, ATTR_PROTECTED, "SCREEN THREE"),
            ScreenField(4, 2, ATTR_PROTECTED, "DETAIL PAGE"),
            ScreenField(6, 2, ATTR_PROTECTED, "ROW 1 ALPHA   00001"),
            ScreenField(7, 2, ATTR_PROTECTED, "ROW 2 BRAVO   00002"),
            ScreenField(8, 2, ATTR_PROTECTED, "ROW 3 CHARLIE 00003"),
            ScreenField(24, 2, ATTR_PROTECTED, "READY"),
        ],
    )


class Tn3270Server:
    """An asyncio TN3270/TN3270E server with selectable behaviour."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        scenario: Scenario = Scenario.NORMAL,
        code_page: str = "cp037",
        rows: int = 24,
        columns: int = 80,
        delay_seconds: float = 2.0,
    ) -> None:
        self.host = host
        self.requested_port = port
        # Coerced, not stored as given. Every behaviour below is selected with
        # ``is``, so a caller that passed the scenario's string value would get
        # a server that negotiated normally and quietly exercised nothing --
        # a test claiming to cover a failure it never produced. Scenario()
        # raises on a value that is not one of them.
        self.scenario = Scenario(scenario)
        self.code_page = code_page
        self.rows = rows
        self.columns = columns
        self.delay_seconds = delay_seconds
        self._server: asyncio.AbstractServer | None = None
        self.port = 0
        #: Device types requested by clients, in order. Tests assert on this
        #: to prove the gateway asked for what it said it asked for.
        self.negotiated_device_types: list[str] = []
        self.inbound: list[InboundRecord] = []
        self.connection_count = 0
        #: Live client writers. asyncio's wait_closed() waits for open
        #: connection handlers, so a server with a client still attached never
        #: finishes closing. Tracking them gives stop() something to close.
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> Tn3270Server:
        self._server = await asyncio.start_server(
            self._handle, host=self.host, port=self.requested_port
        )
        sockets = self._server.sockets or ()
        if sockets:
            self.port = sockets[0].getsockname()[1]
        LOG.info(
            "fixture listening on %s:%d scenario=%s",
            self.host,
            self.port,
            self.scenario,
        )
        return self

    async def stop(self) -> None:
        if self._server is None:
            return
        self._server.close()
        for writer in list(self._writers):
            with contextlib.suppress(Exception):
                writer.close()
        self._writers.clear()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._server.wait_closed(), timeout=2)
        self._server = None

    async def __aenter__(self) -> Tn3270Server:
        return await self.start()

    async def __aexit__(self, *_: object) -> None:
        await self.stop()

    # ------------------------------------------------------------- connection

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connection_count += 1
        peer = writer.get_extra_info("peername")
        LOG.info("connection from %s", peer)
        self._writers.add(writer)
        try:
            if self.scenario is Scenario.RESET_ON_CONNECT:
                await self._abort(writer)
                return

            if self.scenario is Scenario.SLOW_CONNECT:
                await asyncio.sleep(self.delay_seconds)

            if self.scenario is Scenario.MALFORMED_NEGOTIATION:
                # A subnegotiation that ends without IAC SE, then silence.
                writer.write(bytes([IAC, SB, OPT_TN3270E, E_SEND, E_DEVICE_TYPE]))
                await writer.drain()
                await asyncio.sleep(self.delay_seconds * 3)
                return

            if self.scenario is Scenario.PLAIN_TN3270:
                ok = await self._negotiate_plain(reader, writer)
            else:
                ok = await self._negotiate_tn3270e(reader, writer)
            if not ok:
                return

            await self._serve(reader, writer)
        except (ConnectionResetError, asyncio.IncompleteReadError, BrokenPipeError):
            LOG.info("client went away: %s", peer)
        except Exception:
            LOG.exception("fixture handler failed")
        finally:
            self._writers.discard(writer)
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()

    async def _abort(self, writer: asyncio.StreamWriter) -> None:
        """Reset rather than close, so the client sees ECONNRESET."""
        sock = writer.get_extra_info("socket")
        if sock is not None:
            import socket as _socket
            import struct

            with contextlib.suppress(OSError):
                sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_LINGER, struct.pack("ii", 1, 0))
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()

    # ------------------------------------------------------------ negotiation

    async def _negotiate_tn3270e(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> bool:
        writer.write(bytes([IAC, DO, OPT_TN3270E]))
        await writer.drain()

        reply = await self._read_telnet(reader)
        if reply != bytes([IAC, WILL, OPT_TN3270E]):
            LOG.info("client declined TN3270E (%r); falling back to plain", reply)
            return await self._negotiate_plain(reader, writer, already_read=reply)

        writer.write(bytes([IAC, SB, OPT_TN3270E, E_SEND, E_DEVICE_TYPE, IAC, SE]))
        await writer.drain()

        request = await self._read_telnet(reader)
        device_type = self._device_type_from_request(request)
        if device_type is None:
            LOG.warning("no DEVICE-TYPE REQUEST in %r", request)
            return False
        self.negotiated_device_types.append(device_type)

        if self.scenario is Scenario.DEVICE_REJECT:
            writer.write(
                bytes(
                    [
                        IAC,
                        SB,
                        OPT_TN3270E,
                        E_DEVICE_TYPE,
                        E_REJECT,
                        E_REASON,
                        REASON_INV_DEVICE_TYPE,
                        IAC,
                        SE,
                    ]
                )
            )
            await writer.drain()
            await asyncio.sleep(0.2)
            return False

        device_name = "FIXTRM01"
        writer.write(
            bytes([IAC, SB, OPT_TN3270E, E_DEVICE_TYPE, E_IS])
            + device_type.encode("ascii")
            + bytes([E_CONNECT])
            + device_name.encode("ascii")
            + bytes([IAC, SE])
        )
        await writer.drain()

        # The client answers DEVICE-TYPE IS with FUNCTIONS REQUEST. Agree to
        # exactly what it asked for, which is RESPONSES (0x02).
        functions = await self._read_telnet(reader)
        requested = self._functions_from(functions)
        writer.write(
            bytes([IAC, SB, OPT_TN3270E, E_FUNCTIONS, E_IS]) + requested + bytes([IAC, SE])
        )
        await writer.drain()
        return True

    async def _negotiate_plain(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        already_read: bytes | None = None,
    ) -> bool:
        if already_read is None:
            writer.write(bytes([IAC, DO, OPT_TERMINAL_TYPE]))
            await writer.drain()
            await self._read_telnet(reader)
        else:
            writer.write(bytes([IAC, DO, OPT_TERMINAL_TYPE]))
            await writer.drain()
            await self._read_telnet(reader)

        writer.write(bytes([IAC, SB, OPT_TERMINAL_TYPE, TT_SEND, IAC, SE]))
        await writer.drain()
        is_reply = await self._read_telnet(reader)
        if len(is_reply) > 4 and is_reply[3] == TT_IS:
            name = is_reply[4:].split(bytes([IAC]))[0].decode("ascii", "replace")
            self.negotiated_device_types.append(name.split("@")[0])

        for command, option in (
            (DO, OPT_EOR),
            (WILL, OPT_EOR),
            (DO, OPT_BINARY),
            (WILL, OPT_BINARY),
        ):
            writer.write(bytes([IAC, command, option]))
        await writer.drain()
        # Drain the four confirmations without insisting on their order.
        for _ in range(4):
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._read_telnet(reader), timeout=0.5)
        return True

    @staticmethod
    def _device_type_from_request(data: bytes) -> str | None:
        marker = bytes([IAC, SB, OPT_TN3270E, E_DEVICE_TYPE, E_REQUEST])
        if not data.startswith(marker):
            return None
        body = data[len(marker) :]
        for terminator in (bytes([IAC, SE]), bytes([E_CONNECT]), bytes([E_ASSOCIATE])):
            index = body.find(terminator)
            if index >= 0:
                body = body[:index]
        return body.decode("ascii", "replace") or None

    @staticmethod
    def _functions_from(data: bytes) -> bytes:
        marker = bytes([IAC, SB, OPT_TN3270E, E_FUNCTIONS, E_REQUEST])
        if not data.startswith(marker):
            return b"\x02"
        body = data[len(marker) :]
        index = body.find(bytes([IAC, SE]))
        if index >= 0:
            body = body[:index]
        return body or b"\x02"

    async def _read_telnet(self, reader: asyncio.StreamReader) -> bytes:
        """Read one telnet command or subnegotiation."""
        first = await reader.readexactly(1)
        if first[0] != IAC:
            return first
        second = await reader.readexactly(1)
        if second[0] in (WILL, WONT, DO, DONT):
            return first + second + await reader.readexactly(1)
        if second[0] == SB:
            out = bytearray(first + second)
            while True:
                byte = await reader.readexactly(1)
                out += byte
                if len(out) >= 2 and out[-2] == IAC and out[-1] == SE:
                    return bytes(out)
        return first + second

    # ----------------------------------------------------------------- serving

    async def _write_screen(
        self,
        writer: asyncio.StreamWriter,
        screen: ScreenDefinition,
        *,
        tn3270e: bool = True,
    ) -> None:
        payload = screen.datastream(self.code_page)
        if tn3270e:
            payload = bytes(5) + payload  # 3270-DATA header, no response needed
        writer.write(payload + bytes([IAC, EOR]))
        await writer.drain()

    async def _read_record(self, reader: asyncio.StreamReader) -> bytes:
        """Read one inbound record, up to IAC EOR."""
        out = bytearray()
        while True:
            byte = await reader.readexactly(1)
            if byte[0] == IAC:
                nxt = await reader.readexactly(1)
                if nxt[0] == EOR:
                    return bytes(out)
                if nxt[0] == IAC:
                    out += b"\xff"
                    continue
                # A telnet command mid-stream, e.g. IP from ATTN.
                if nxt[0] in (WILL, WONT, DO, DONT):
                    await reader.readexactly(1)
                continue
            out += byte

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        tn3270e = self.scenario is not Scenario.PLAIN_TN3270
        rows, columns = self.rows, self.columns

        if self.scenario is Scenario.NEVER_UNLOCK_AT_START:
            screen = first_screen(rows, columns)
            screen.restore_keyboard = False
            await self._write_screen(writer, screen, tn3270e=tn3270e)
        elif self.scenario is Scenario.PARTIAL_DATA:
            # Half a record, then nothing: the client must not treat the
            # fragment as a screen.
            payload = first_screen(rows, columns).datastream(self.code_page)
            head = (bytes(5) if tn3270e else b"") + payload[: len(payload) // 2]
            writer.write(head)
            await writer.drain()
            await asyncio.sleep(self.delay_seconds * 3)
            return
        else:
            await self._write_screen(writer, first_screen(rows, columns), tn3270e=tn3270e)

        while True:
            raw = await self._read_record(reader)
            record = parse_inbound(raw, tn3270e=tn3270e)
            if record is None:
                continue
            self.inbound.append(record)
            LOG.info("inbound %s data=%r", record.key_name, record.text(self.code_page))

            if self.scenario is Scenario.RESET_AFTER_ENTER and record.aid == AID_ENTER:
                await self._abort(writer)
                return
            if self.scenario is Scenario.DISCONNECT_AFTER_ENTER and record.aid == AID_ENTER:
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()
                return
            if self.scenario is Scenario.NO_SCREEN_UPDATE:
                # Accept the AID and write nothing. The keyboard stays locked,
                # which is exactly the state a hung transaction leaves.
                continue
            if self.scenario is Scenario.PERMANENT_KEYLOCK:
                screen = echo_screen(record.text(self.code_page), record.key_name, rows, columns)
                screen.restore_keyboard = False
                await self._write_screen(writer, screen, tn3270e=tn3270e)
                continue
            if self.scenario is Scenario.DELAYED_RESPONSE:
                await asyncio.sleep(self.delay_seconds)
            if self.scenario is Scenario.LATE_UNLOCK:
                locked = echo_screen(record.text(self.code_page), record.key_name, rows, columns)
                locked.restore_keyboard = False
                await self._write_screen(writer, locked, tn3270e=tn3270e)
                await asyncio.sleep(self.delay_seconds)
                unlock = ScreenDefinition(
                    name="UNLOCK",
                    rows=rows,
                    columns=columns,
                    fields=[ScreenField(24, 2, ATTR_PROTECTED, "KEYBOARD RESTORED")],
                    restore_keyboard=True,
                )
                await self._write_screen(writer, unlock, tn3270e=tn3270e)
                continue
            if self.scenario is Scenario.SUCCESSIVE_UPDATES:
                for step in range(1, 4):
                    partial = ScreenDefinition(
                        name=f"STEP-{step}",
                        rows=rows,
                        columns=columns,
                        fields=[
                            ScreenField(1, 60, ATTR_PROTECTED, f"STEP {step} OF 3"),
                            ScreenField(10, 2, ATTR_PROTECTED, "WORKING"),
                        ],
                        restore_keyboard=step == 3,
                    )
                    await self._write_screen(writer, partial, tn3270e=tn3270e)
                    await asyncio.sleep(0.15)
                final = echo_screen(record.text(self.code_page), record.key_name, rows, columns)
                await self._write_screen(writer, final, tn3270e=tn3270e)
                continue
            if self.scenario is Scenario.SIZE_CHANGE:
                alt = third_screen(32, 80)
                alt.alternate = True
                await self._write_screen(writer, alt, tn3270e=tn3270e)
                continue

            # Normal behaviour: PF3 returns to screen one, PF8 shows screen
            # three, anything else echoes what arrived.
            if record.key_name == "PF3":
                await self._write_screen(writer, first_screen(rows, columns), tn3270e=tn3270e)
            elif record.key_name == "PF8":
                await self._write_screen(writer, third_screen(rows, columns), tn3270e=tn3270e)
            else:
                await self._write_screen(
                    writer,
                    echo_screen(record.text(self.code_page), record.key_name, rows, columns),
                    tn3270e=tn3270e,
                )


async def _amain() -> int:
    parser = argparse.ArgumentParser(description="TN3270E protocol test fixture")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3270)
    parser.add_argument("--scenario", default=Scenario.NORMAL, choices=[s.value for s in Scenario])
    parser.add_argument("--rows", type=int, default=24)
    parser.add_argument("--columns", type=int, default=80)
    parser.add_argument("--code-page", default="cp037")
    parser.add_argument("--delay-seconds", type=float, default=2.0)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    server = Tn3270Server(
        host=args.host,
        port=args.port,
        scenario=Scenario(args.scenario),
        rows=args.rows,
        columns=args.columns,
        code_page=args.code_page,
        delay_seconds=args.delay_seconds,
    )
    await server.start()
    print(f"TN3270 fixture on {server.host}:{server.port} scenario={server.scenario}")
    try:
        await asyncio.Event().wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await server.stop()
    return 0


def main() -> int:
    try:
        return asyncio.run(_amain())
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
