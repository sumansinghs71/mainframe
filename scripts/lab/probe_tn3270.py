"""Probe a TN3270 endpoint and report what it actually is.

Used by `make lab-health`. It does not import the gateway: a health check that
depends on the thing it is checking is not a health check. It opens a socket,
reads whatever telnet negotiation the server starts, and reports which
protocol it saw -- so "the port is open" and "a TN3270 server is listening"
are distinguishable.
"""

from __future__ import annotations

import argparse
import socket
import sys

IAC = 0xFF
DO = 0xFD
WILL = 0xFB
SB = 0xFA
OPT_TN3270E = 0x28
OPT_TERMINAL_TYPE = 0x18
OPT_BINARY = 0x00
OPT_EOR = 0x19

NAMES = {
    OPT_TN3270E: "TN3270E",
    OPT_TERMINAL_TYPE: "TERMINAL-TYPE",
    OPT_BINARY: "TRANSMIT-BINARY",
    OPT_EOR: "END-OF-RECORD",
}


def probe(host: str, port: int, timeout: float) -> int:
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            try:
                data = sock.recv(256)
            except TimeoutError:
                print(  # noqa: T201
                    f"FAIL {host}:{port} accepted a connection and sent nothing within "
                    f"{timeout}s. A port being open is not a TN3270 server."
                )
                return 1
    except OSError as exc:
        print(f"FAIL cannot connect to {host}:{port}: {exc}")  # noqa: T201
        return 1

    if not data:
        print(f"FAIL {host}:{port} closed the connection immediately.")  # noqa: T201
        return 1

    options: list[str] = []
    index = 0
    while index + 2 < len(data) + 1:
        if data[index] != IAC:
            index += 1
            continue
        if index + 2 >= len(data) + 1:
            break
        command = data[index + 1]
        if command in (DO, WILL) and index + 2 < len(data):
            options.append(f"{'DO' if command == DO else 'WILL'} {NAMES.get(data[index + 2], data[index + 2])}")
            index += 3
            continue
        if command == SB:
            options.append("SB")
        index += 2

    if not options:
        print(  # noqa: T201
            f"FAIL {host}:{port} answered with {data[:32]!r}, which is not telnet negotiation."
        )
        return 1

    tn3270e = any("TN3270E" in o for o in options)
    print(  # noqa: T201
        f"OK {host}:{port} is negotiating telnet: {', '.join(options)}"
        + ("  [TN3270E offered]" if tn3270e else "  [plain TN3270]")
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3270)
    parser.add_argument("--timeout", type=float, default=15.0)
    args = parser.parse_args()
    return probe(args.host, args.port, args.timeout)


if __name__ == "__main__":
    sys.exit(main())
