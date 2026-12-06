"""TLS to a host: the first handshake this code has ever performed.

`tls: required` existed from the first commit. It was typed, reviewed, mapped
to explicit `(secure, verifycert)` arguments, and documented as "TLS, with
certificate and hostname verification". Nothing had ever run it, because no
host within reach speaks TLS, and `docs/testing/TEST_MATRIX.md` carried it at
**written** for exactly that reason.

So `lab/tls-proxy` puts real TLS in front of the real MVS system: the gateway
performs a genuine handshake against a genuine chain and then speaks TN3270 to
a mainframe. What that measures is the **gateway's** TLS behaviour, which is
what was unverified. It is not evidence that a mainframe speaks TLS, and
nothing here says it is.

The suite that matters is the negative half. Two of the three certificates are
rejections, and the valid-but-wrong-name one is the reason this file exists:

* it is signed by a CA the gateway trusts,
* it is in date, well formed, and for a name that is not the one connected to,
* and before the fix in this commit the gateway **accepted it**.

The terminal library sets `check_hostname` from an environment variable and
from nothing else, so `verifycert=True` bought certificate verification and
not hostname verification. `required` therefore accepted any certificate any
trusted CA had ever issued, for any name -- which is most of what a
certificate is for.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from conftest import ALL_SCOPES, DEV_SECRET, PORT, auth, do_action

if TYPE_CHECKING:
    pass

#: Its own marker, not `integration`: this suite needs a TLS proxy in front of
#: the host, which the other does not, so it is opted into separately and runs
#: as its own stage.
#:
#: It also used to wreck the lab. The first proxy opened its upstream
#: connection the moment the handshake completed, so every rejected
#: certificate still cost the host one of its seven terminals; nine of them
#: exhausted the pool and left the real-host suite failing on blank screens
#: until the system was re-IPLed. `lab/tls-proxy` now opens nothing upstream
#: until the client has accepted the certificate. Measured after that: this
#: suite followed immediately by the real-host suite, no re-IPL, 21 passed.
pytestmark = pytest.mark.tls

REPO = Path(__file__).resolve().parents[2]
PROXY = REPO / "lab" / "tls-proxy" / "tls_proxy.py"
CERTS = REPO / "lab" / "tls-proxy" / "certs.py"

#: The TLS port the proxy listens on, in front of the plaintext host port.
#: Not 3271: `scripts/lab/smoke.sh` starts the protocol fixture there.
TLS_PORT = 3272

#: The name the good certificate carries, and the name the gateway is asked to
#: reach. It resolves to loopback without touching the machine's hosts file.
HOSTNAME = "localhost"


def _wait_for_port(port: int, *, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    last: OSError | None = None
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError as exc:
            last = exc
            time.sleep(0.1)
    raise AssertionError(f"nothing listening on 127.0.0.1:{port} after {timeout}s: {last}")


@pytest.fixture(scope="module")
def tls_material(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """A CA, a second CA, and three leaf certificates. Generated, never committed."""
    sys.path.insert(0, str(CERTS.parent))
    try:
        import certs  # type: ignore[import-not-found]
    finally:
        sys.path.pop(0)
    return certs.generate(tmp_path_factory.mktemp("tls"))


@pytest.fixture
def tls_proxy(tls_material: Any) -> Any:
    """Start the TLS proxy with a chosen certificate, in front of the real host.

    Returns a factory rather than a running proxy: each test picks which
    certificate the "mainframe" should present, which is the whole design of
    this file.
    """
    processes: list[subprocess.Popen[bytes]] = []

    def start(certificate: Path, key: Path) -> int:
        # One proxy per test, and this refuses the second rather than
        # appearing to honour it. A second process cannot bind the port the
        # first holds, `_wait_for_port` would succeed against the *first*, and
        # the test would then measure the previous certificate while reading
        # as though it had chosen a new one. A capture harness written against
        # this fixture did exactly that and reported a rejected certificate as
        # accepted.
        if processes:
            raise AssertionError(
                "the TLS proxy is already running with another certificate; "
                "one certificate per test, because the second process cannot "
                "take the port from the first"
            )
        process = subprocess.Popen(  # noqa: S603 - fixed argv, repository paths
            [
                sys.executable,
                str(PROXY),
                "--listen",
                str(TLS_PORT),
                "--target",
                f"127.0.0.1:{PORT}",
                "--cert",
                str(certificate),
                "--key",
                str(key),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        processes.append(process)
        _wait_for_port(TLS_PORT)
        return TLS_PORT

    yield start

    for process in processes:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover - belt and braces
            process.kill()
            process.wait(timeout=5)
    # The port must be free before the next test binds it.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", TLS_PORT), timeout=0.2):
                time.sleep(0.1)
        except OSError:
            return


def _gateway(
    tmp_path: Path,
    trust_store: Path | None,
    *,
    tls: str = "required",
    port: int = TLS_PORT,
    host: str = HOSTNAME,
) -> Any:
    """A gateway whose only target is the TLS proxy, reached by hostname."""
    from fastapi.testclient import TestClient

    from mainframe_gateway.api.app import create_app
    from mainframe_gateway.config.settings import Settings

    tmp_path.mkdir(parents=True, exist_ok=True)
    policy = tmp_path / "policy.tls.json"
    target: dict[str, Any] = {
        "targetId": "lab-mvs-tls",
        "host": host,
        "port": port,
        "tls": tls,
        "environment": "lab",
        "tenants": ["lab"],
        "principals": ["*"],
        "allowedHostnames": [host],
        # localhost resolves to both families, and the policy checks every
        # address getaddrinfo returns -- so omitting ::1 is a 403, correctly.
        "allowedNetworks": ["127.0.0.0/8", "::1/128"],
        "deviceTypes": ["IBM-3278-2"],
        "allowedActions": ["*"],
        "maxSessions": 2,
        "requireExpectedScreenVersionFor": [],
        "requireApprovalFor": [],
    }
    if trust_store is not None:
        target["trustStore"] = str(trust_store)
    policy.write_text(json.dumps({"version": "tls-v1", "targets": [target]}))

    settings = Settings(
        environment="development",
        mode="standalone",
        dev_auth_enabled=True,
        dev_auth_secret=DEV_SECRET,
        policy_file=policy,
        allow_private_destinations=True,
        max_sessions_total=4,
        max_sessions_per_tenant=2,
        connect_timeout_ms=30_000,
        readiness_timeout_ms=30_000,
        max_action_timeout_ms=60_000,
        audit_sink="none",
    )
    client = TestClient(create_app(settings))
    client.__enter__()
    return client


def _session(client: Any) -> Any:
    token = client.post(
        "/dev/token",
        json={"subject": "tls", "tenant": "lab", "scopes": ALL_SCOPES},
    ).json()["accessToken"]
    created = client.post(
        "/v1/mainframe/sessions",
        json={"targetId": "lab-mvs-tls", "terminal": {"deviceType": "IBM-3278-2"}},
        headers=auth(token),
    )
    return token, created


# --------------------------------------------------------------- the good case


def test_a_tls_session_reaches_the_host_and_reports_what_it_verified(
    tmp_path: Path, tls_material: Any, tls_proxy: Any
) -> None:
    """A real handshake, and a real screen behind it.

    Three claims are read back from the connection rather than from the
    request: the transport is secure, the certificate was verified, and the
    hostname was verified. The third is the one that was false until this
    commit.
    """
    tls_proxy(tls_material.good_certificate, tls_material.good_key)
    client = _gateway(tmp_path, tls_material.ca_certificate)
    try:
        token, created = _session(client)
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["state"] == "READY"

        terminal = body["terminal"]
        assert terminal["secure"] is True, "a TLS session that does not say it is secure"
        assert terminal["certificateVerified"] is True
        assert terminal["hostnameVerified"] is True, (
            "the handshake did not verify the hostname, which is what this "
            "target requires and what the connection was allowed to proceed on"
        )

        # And it is still a mainframe on the other side of it.
        screen = client.get(
            f"/v1/mainframe/sessions/{body['sessionId']}/screen", headers=auth(token)
        )
        assert screen.status_code == 200, screen.text
        text = "\n".join(screen.json()["rows"])
        assert "The MVS 3.8j" in text, f"TLS connected, but not to the host:\n{text}"

        # A whole action over TLS, not just a connect.
        found = do_action(
            client,
            token,
            body["sessionId"],
            {"action": "search", "text": "The MVS 3.8j"},
        )
        assert found.status_code == 200, found.text
        assert found.json()["data"]["found"] is True
    finally:
        client.__exit__(None, None, None)


# ----------------------------------------------------------- the negative cases


def test_a_valid_certificate_for_the_wrong_name_is_refused(
    tmp_path: Path, tls_material: Any, tls_proxy: Any
) -> None:
    """The test this file was written for.

    The certificate is signed by the CA the gateway trusts, is in date and is
    well formed. Its name is `other.lab.invalid` and the gateway connected to
    `localhost`. Before this commit the session was created successfully: the
    library had been asked to verify the certificate, which it did, and
    hostname verification was off, which nobody had measured.
    """
    tls_proxy(tls_material.wrong_name_certificate, tls_material.wrong_name_key)
    client = _gateway(tmp_path, tls_material.ca_certificate)
    try:
        _token, created = _session(client)
        assert created.status_code >= 400, (
            f"a certificate for another host was accepted; the gateway replied "
            f"{created.status_code}: {created.text}"
        )
        # The code, exactly, and not CONNECT_TIMEOUT. This assertion used to
        # accept either, and the run that captured the evidence showed it was
        # getting CONNECT_TIMEOUT: a refused certificate reported as a
        # timeout, which is retry-safe-looking and wrong. The adapter now
        # recognises the ssl.SSLError out of the lost-session triple.
        assert created.json()["code"] == "TLS_HANDSHAKE_FAILED", created.text
        assert "Hostname mismatch" in created.json()["message"], created.text
    finally:
        client.__exit__(None, None, None)


def test_a_certificate_from_an_untrusted_ca_is_refused(
    tmp_path: Path, tls_material: Any, tls_proxy: Any
) -> None:
    """Right name, wrong chain. The trust store is the only thing saying no."""
    tls_proxy(tls_material.untrusted_certificate, tls_material.untrusted_key)
    client = _gateway(tmp_path, tls_material.ca_certificate)
    try:
        _token, created = _session(client)
        assert created.status_code >= 400, (
            f"a certificate from an untrusted CA was accepted; the gateway "
            f"replied {created.status_code}: {created.text}"
        )
        assert created.json()["code"] == "TLS_HANDSHAKE_FAILED", created.text
        assert "unable to get local issuer certificate" in created.json()["message"], created.text
    finally:
        client.__exit__(None, None, None)


def test_the_trust_store_is_what_makes_the_difference(
    tmp_path: Path, tls_material: Any, tls_proxy: Any
) -> None:
    """The same certificate, accepted with the CA configured and refused without.

    Without this, "the untrusted certificate was refused" could as easily mean
    the proxy was broken, or TLS never worked at all. The only thing that
    changes between the two halves is whether the gateway was given the CA.
    """
    tls_proxy(tls_material.good_certificate, tls_material.good_key)

    without = _gateway(tmp_path / "without", None)
    try:
        _token, created = _session(without)
        assert created.status_code >= 400, (
            "a certificate from a CA the platform has never heard of was "
            f"accepted with no trust store configured: {created.text}"
        )
    finally:
        without.__exit__(None, None, None)

    with_ca = _gateway(tmp_path / "with", tls_material.ca_certificate)
    try:
        _token, created = _session(with_ca)
        assert created.status_code == 201, (
            f"the same certificate was refused with its own CA configured: {created.text}"
        )
        assert created.json()["terminal"]["hostnameVerified"] is True
    finally:
        with_ca.__exit__(None, None, None)


def test_a_plaintext_target_still_connects_to_the_checked_address(tmp_path: Path) -> None:
    """The TLS change must not have altered the plaintext path.

    A plaintext target connects to the resolved, policy-checked literal rather
    than to the name, because nothing else is defending that destination and a
    second DNS answer must not be able to redirect it. No proxy here: this
    goes straight at the host's own port.
    """
    # An address, not a name. A plaintext target in this lab is reached at the
    # literal the real-host suite uses; pointing it at `localhost` would pick
    # between two families on a dual-stack machine, which is its own problem
    # and not this test's. See "known limitations" in docs/operations.
    client = _gateway(tmp_path, None, tls="plaintext", port=PORT, host="127.0.0.1")
    try:
        _token, created = _session(client)
        assert created.status_code == 201, created.text
        terminal = created.json()["terminal"]
        assert terminal["secure"] is False
        assert terminal["certificateVerified"] is False
        assert terminal["hostnameVerified"] is False
    finally:
        client.__exit__(None, None, None)


def test_a_trust_store_on_a_plaintext_target_is_a_configuration_error(
    tmp_path: Path, tls_material: Any
) -> None:
    """A CA bundle where no certificate is verified reads as protection applied.

    Refused at policy load, which is startup, rather than ignored.
    """
    with pytest.raises(Exception, match="trust store"):
        _gateway(tmp_path, tls_material.ca_certificate, tls="plaintext")


def test_a_trust_store_that_is_not_there_is_a_configuration_error(
    tmp_path: Path,
) -> None:
    """Found at startup, not at the first session against a real mainframe."""
    with pytest.raises(Exception, match="not a file"):
        _gateway(tmp_path, tmp_path / "no-such-ca.crt")
