"""A TLS-terminating proxy, so that TLS to a host can actually be exercised.

No mainframe in this project's reach speaks TLS. Hercules' integrated 3270
server is plaintext, and that is why `TlsRequirement.REQUIRED` had never once
performed a handshake: the code path existed, was typed and was reviewed, and
nothing had ever run it.

This puts real TLS in front of a real host. It accepts a TLS connection,
verifies nothing about the client, and splices the plaintext through to
whatever is behind it -- so the gateway performs a genuine handshake against a
genuine certificate chain and then speaks TN3270 to a genuine MVS system.

It opens nothing upstream until the client has shown it accepted the
certificate, which keeps the rejection tests away from the host's terminals
entirely. ``_client_rejected_us`` explains why that is not an optimisation.

**It is not evidence that a mainframe speaks TLS**, and nothing in this
repository says it is. What it is evidence of is the gateway's own TLS
behaviour: that `required` verifies the certificate *and* the hostname, that
it refuses the connection when either was not verified, and that a private CA
can be supplied. Those are properties of this code, and this is the only way
to measure them short of a host nobody here has.

Run it with a certificate and key:

    python lab/tls-proxy/tls_proxy.py \\
        --listen 3271 --target 127.0.0.1:3270 \\
        --cert /tmp/ca/host.crt --key /tmp/ca/host.key

`scripts/lab/make-tls-certs.sh` produces a CA, a correct certificate and the
two wrong ones the negative tests need.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import socket
import ssl
import sys
import threading

LOG = logging.getLogger("tls-proxy")

#: One TCP segment's worth is plenty; this is a 1920-byte screen, not a file
#: transfer, and a smaller buffer keeps the splice honest about latency.
CHUNK = 8192


def _splice(source: socket.socket, sink: socket.socket, label: str) -> None:
    """Copy one direction until it closes, then half-close the other side.

    Half-closing rather than slamming both sockets shut matters: a 3270
    session ends with the host closing its side, and a proxy that tears down
    both directions at once would turn an orderly disconnect into a reset and
    make the gateway report a lost session where there was none.
    """
    try:
        while True:
            data = source.recv(CHUNK)
            if not data:
                break
            sink.sendall(data)
    except OSError as exc:
        LOG.debug("%s: %s", label, exc)
    finally:
        with contextlib.suppress(OSError):
            sink.shutdown(socket.SHUT_WR)


#: How long to wait, after our side of the handshake completes, for the client
#: to object. See `_client_rejected_us`.
SETTLE_SECONDS = 0.25


def _client_rejected_us(client: ssl.SSLSocket) -> bool:
    """Has the client already given up on our certificate?

    The server half of a TLS handshake can complete while the client is still
    deciding. A client that does not like the certificate sends a fatal alert
    and closes, and that arrives within a round trip of ``wrap_socket``
    returning.

    This matters because of what is behind the proxy. A TN3270 server speaks
    first, so a connection opened upstream immediately is a connection on
    which the host assigns one of its seven terminals and draws a screen. Tear
    that down abruptly and the device is not reliably reclaimed: nine such
    connections exhausted the lab's device pool and left the real-host suite
    failing on blank screens until the system was re-IPLed. Found by running
    the two suites back to back.

    So the rejection cases, which are most of these tests, never reach the
    host at all. A client that is happy says nothing here -- it is waiting for
    the host to speak -- so the wait costs a quarter of a second on the
    connections that go on to do work, and nothing on the ones that do not.
    """
    client.settimeout(SETTLE_SECONDS)
    try:
        return client.recv(1) == b""
    except TimeoutError:
        return False  # still waiting for the host: the client is content
    except (ssl.SSLError, OSError) as exc:
        LOG.info("client went away after the handshake: %s", exc)
        return True
    finally:
        client.settimeout(None)


def _serve_one(client: ssl.SSLSocket, target: tuple[str, int]) -> None:
    if _client_rejected_us(client):
        client.close()
        return

    try:
        upstream = socket.create_connection(target, timeout=10)
    except OSError as exc:
        LOG.warning("cannot reach %s:%d: %s", *target, exc)
        client.close()
        return

    LOG.info("spliced %s -> %s:%d", client.getpeername(), *target)
    threads = [
        threading.Thread(target=_splice, args=(client, upstream, "client->host"), daemon=True),
        threading.Thread(target=_splice, args=(upstream, client, "host->client"), daemon=True),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    client.close()
    upstream.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", type=int, required=True, help="TLS port to listen on.")
    parser.add_argument("--target", required=True, help="host:port to splice through to.")
    parser.add_argument("--cert", required=True, help="PEM certificate chain to present.")
    parser.add_argument("--key", required=True, help="PEM private key.")
    parser.add_argument("--bind", default="127.0.0.1", help="Address to listen on.")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(name)s %(message)s", stream=sys.stderr)

    host, _, port = args.target.rpartition(":")
    target = (host, int(port))

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # No client certificates: this proves the gateway's verification of the
    # server, which is the direction a mainframe client has to get right.
    context.verify_mode = ssl.CERT_NONE
    context.load_cert_chain(certfile=args.cert, keyfile=args.key)

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((args.bind, args.listen))
    listener.listen(8)
    LOG.info("TLS on %s:%d -> %s:%d", args.bind, args.listen, *target)

    try:
        while True:
            raw, peer = listener.accept()
            try:
                client = context.wrap_socket(raw, server_side=True)
            except ssl.SSLError as exc:
                # A rejected handshake is the interesting case in half these
                # tests, so it is logged rather than swallowed.
                LOG.info("handshake from %s failed: %s", peer, exc)
                raw.close()
                continue
            threading.Thread(target=_serve_one, args=(client, target), daemon=True).start()
    except KeyboardInterrupt:
        return 0
    finally:
        listener.close()


if __name__ == "__main__":
    raise SystemExit(main())
