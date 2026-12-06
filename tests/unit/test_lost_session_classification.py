"""How a lost session is classified, and why it is not done by substring.

`Tnz.seslost` is `True` or an `exc_info` triple. The adapter has to decide,
from that, whether a connection that went away was a refused device type, a
refused certificate, or an ordinary failure -- because the library performs
both negotiation and the TLS handshake inside asyncio callbacks, so neither
exception ever reaches the call site.

The certificate case is classified by the exception's **type**. It was
reported as `CONNECT_TIMEOUT` until a real certificate was presented to a real
handshake and the error code was read back, which is recorded in
`docs/testing/VERIFICATION.md`; a caller told a certificate rejection is a
timeout will retry it, and it will never improve.
"""

from __future__ import annotations

import ssl

from mainframe_gateway.terminal.adapters.tnz_adapter import _lost_exception, _lost_reason


def test_a_lost_session_with_no_exception_has_no_exception() -> None:
    assert _lost_exception(True) is None
    assert _lost_reason(True) == "host closed the connection"


def test_the_exception_is_taken_out_of_the_triple() -> None:
    error = ssl.SSLCertVerificationError("certificate verify failed")
    triple = (type(error), error, None)

    assert _lost_exception(triple) is error
    assert "SSLCertVerificationError" in _lost_reason(triple)


def test_a_certificate_failure_is_recognised_as_an_ssl_error() -> None:
    """The classification the adapter performs, on the exception it would see.

    `SSLCertVerificationError` is a subclass of `ssl.SSLError`, so one check
    covers a bad chain, an expired certificate and a name that did not match.
    """
    for error in (
        ssl.SSLCertVerificationError("Hostname mismatch, certificate is not valid for 'localhost'"),
        ssl.SSLCertVerificationError("unable to get local issuer certificate"),
        ssl.SSLError("decryption failed or bad record mac"),
    ):
        assert isinstance(_lost_exception((type(error), error, None)), ssl.SSLError)


def test_an_ordinary_connection_failure_is_not_an_ssl_error() -> None:
    """The negative half: this is what keeps every lost session from becoming
    a TLS failure once the check above exists."""
    for error in (
        ConnectionRefusedError(61, "Connection refused"),
        TimeoutError("timed out"),
        OSError("host is down"),
    ):
        assert not isinstance(_lost_exception((type(error), error, None)), ssl.SSLError)


def test_a_malformed_seslost_value_yields_no_exception() -> None:
    """Rather than raising inside the error path, which would replace a usable
    failure with an unusable one."""
    assert _lost_exception("something else") is None
    assert _lost_exception((1, 2)) is None
    assert _lost_exception((ValueError, "not an exception", None)) is None
