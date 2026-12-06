"""Certificates for exercising the gateway's TLS behaviour.

One CA and three leaf certificates, chosen so that each TLS claim the gateway
makes has a negative case:

===============  ==========================  =====================  ===========
file             name in CN and SAN          signed by              expectation
===============  ==========================  =====================  ===========
``host``         ``localhost``               the trusted CA         accepted
``wrongname``    ``other.lab.invalid``       the trusted CA         **refused**
``untrusted``    ``localhost``               a different CA         **refused**
===============  ==========================  =====================  ===========

``wrongname`` is the one that matters. It is a perfectly valid certificate
from a CA the gateway trusts, and the only thing wrong with it is the name --
precisely the certificate a connection with hostname verification switched off
would accept. For the whole life of this repository, that is what
``tls: required`` would have done, because the terminal library sets
``check_hostname = False`` regardless of what it is asked for.

``localhost`` rather than a made-up name because the gateway resolves the
hostname it was given, and a certificate for a name that does not resolve
could not be reached without editing the machine's ``/etc/hosts``.
``other.lab.invalid`` is in the wrong-name certificate only, never connected
to; ``.invalid`` is reserved by RFC 2606 and never resolves.

Generated in process, with ``cryptography``, which is already a dependency.
Nothing is committed: a private key in a repository is a private key in a
repository whether or not it was "only for tests". For a key pair by hand:

    python lab/tls-proxy/certs.py <output-directory>
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

#: The name the good certificate is issued for, and the only one any test
#: connects to.
GOOD_NAME = "localhost"

#: The name on the valid-but-wrong certificate. Never resolved, never reached.
WRONG_NAME = "other.lab.invalid"

#: Short, because these exist for the length of one test run. Long enough that
#: a slow suite cannot expire one mid-run.
VALID_DAYS = 2


@dataclass(frozen=True, slots=True)
class TlsMaterial:
    """Paths to everything a TLS test needs."""

    directory: Path
    ca_certificate: Path
    """The CA to trust. This is what goes in the gateway's trust store."""
    other_ca_certificate: Path
    """A second CA, trusted by nobody, for the untrusted-chain case."""
    good_certificate: Path
    good_key: Path
    wrong_name_certificate: Path
    wrong_name_key: Path
    untrusted_certificate: Path
    untrusted_key: Path


def _key() -> RSAPrivateKey:
    # 2048 rather than 4096: a test run generates five of these, and the point
    # is the chain, not the modulus.
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _window() -> tuple[dt.datetime, dt.datetime]:
    now = dt.datetime.now(dt.UTC)
    # Backdated by an hour so a machine whose clock is slightly behind the one
    # that generated these does not reject them as not-yet-valid.
    return now - dt.timedelta(hours=1), now + dt.timedelta(days=VALID_DAYS)


def _write(path: Path, data: bytes, *, private: bool) -> None:
    path.write_bytes(data)
    path.chmod(0o600 if private else 0o644)


def _write_key(path: Path, key: RSAPrivateKey) -> None:
    _write(
        path,
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ),
        private=True,
    )


def _certificate_authority(common_name: str) -> tuple[x509.Certificate, RSAPrivateKey]:
    key = _key()
    not_before, not_after = _window()
    certificate = (
        x509.CertificateBuilder()
        .subject_name(_name(common_name))
        .issuer_name(_name(common_name))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        # Not decoration. OpenSSL 3 will not build a chain without these:
        # verification fails with "Missing Authority Key Identifier", which
        # looks exactly like an untrusted CA and is not.
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    return certificate, key


def _leaf(
    common_name: str,
    issuer: x509.Certificate,
    issuer_key: RSAPrivateKey,
) -> tuple[x509.Certificate, RSAPrivateKey]:
    key = _key()
    not_before, not_after = _window()

    alternatives: list[x509.GeneralName] = [x509.DNSName(common_name)]
    if common_name == "localhost":
        # So that a connection made to the literal is covered too. The gateway
        # connects by name for TLS, but a test that pins an address should not
        # fail for want of a SAN.
        alternatives.append(x509.IPAddress(ipaddress.ip_address("127.0.0.1")))

    certificate = (
        x509.CertificateBuilder()
        .subject_name(_name(common_name))
        .issuer_name(issuer.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName(alternatives), critical=False)
        .add_extension(
            x509.ExtendedKeyUsage([x509.ObjectIdentifier("1.3.6.1.5.5.7.3.1")]),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
            critical=False,
        )
        .sign(issuer_key, hashes.SHA256())
    )
    return certificate, key


def generate(directory: Path) -> TlsMaterial:
    """Write a CA, a second CA and three leaf certificates into ``directory``."""
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)

    ca, ca_key = _certificate_authority("Mainframe Gateway Lab CA")
    other_ca, other_ca_key = _certificate_authority("Mainframe Gateway Lab CA (untrusted)")

    pem = serialization.Encoding.PEM
    material = TlsMaterial(
        directory=directory,
        ca_certificate=directory / "ca.crt",
        other_ca_certificate=directory / "other-ca.crt",
        good_certificate=directory / "host.crt",
        good_key=directory / "host.key",
        wrong_name_certificate=directory / "wrongname.crt",
        wrong_name_key=directory / "wrongname.key",
        untrusted_certificate=directory / "untrusted.crt",
        untrusted_key=directory / "untrusted.key",
    )

    _write(material.ca_certificate, ca.public_bytes(pem), private=False)
    _write(material.other_ca_certificate, other_ca.public_bytes(pem), private=False)

    for name, issuer, issuer_key, cert_path, key_path in (
        (GOOD_NAME, ca, ca_key, material.good_certificate, material.good_key),
        (WRONG_NAME, ca, ca_key, material.wrong_name_certificate, material.wrong_name_key),
        (
            GOOD_NAME,
            other_ca,
            other_ca_key,
            material.untrusted_certificate,
            material.untrusted_key,
        ),
    ):
        certificate, key = _leaf(name, issuer, issuer_key)
        _write(cert_path, certificate.public_bytes(pem), private=False)
        _write_key(key_path, key)

    return material


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(f"usage: {Path(sys.argv[0]).name} <output-directory>", file=sys.stderr)
        return 64

    directory = Path(args[0]).expanduser().resolve()
    if Path(__file__).resolve().parents[2] in (directory, *directory.parents):
        print(
            f"refusing to write private keys inside the repository: {directory}",
            file=sys.stderr,
        )
        return 64

    material = generate(directory)
    print(f"wrote to {material.directory}:")
    print(f"  CA to trust:       {material.ca_certificate}")
    print(f"  good certificate:  {material.good_certificate} (CN={GOOD_NAME})")
    print(f"  wrong name:        {material.wrong_name_certificate} (CN={WRONG_NAME})")
    print(f"  untrusted chain:   {material.untrusted_certificate}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
