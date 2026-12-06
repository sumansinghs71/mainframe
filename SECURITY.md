# Security

This gateway sits between a REST caller and a mainframe terminal session. A
weakness in it is a weakness in whatever that terminal can reach, which in
most installations is a system of record. Please treat it accordingly.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting on this repository
(**Security → Report a vulnerability**). It is private to the maintainers and
does not create a public issue.

Please do not open a public issue for a vulnerability first.

Include what you have: the version or commit, the configuration that matters
(with secrets removed), what you observed, and what you expected. A
proof-of-concept is welcome and not required.

**Never include real mainframe hostnames, LU names, credentials, or captured
screens.** A 3270 screen is a business record; if a screen is essential to
the report, redact it or describe its shape.

You should get an acknowledgement within a week. If a fix is warranted it
lands with a test that fails without it, and the report is credited in the
changelog unless you would rather it was not.

## What is in scope

Anything that lets a caller reach a destination, an action, a session or a
screen it was not authorised for; anything that weakens a security control
without saying so; and anything that makes the gateway report a verification
it did not perform. That last category is not theoretical — it is the bug
class this project has found most often, and `tls: required` was an instance
of it until the handshake was finally exercised against a real certificate.

Out of scope: the mainframe's own security, the terminal library's behaviour
when the gateway's own mitigations are removed, and `lab/` — which exists to
be driven in ways a production deployment is not. `lab/protocol-server` and
`lab/tls-proxy` accept anything on purpose.

## What the gateway does, and what it does not

Verified claims only. `docs/testing/TEST_MATRIX.md` carries the claim level
for each, and `docs/testing/VERIFICATION.md` carries the evidence.

### Authentication and authorisation

- Every endpoint except liveness and readiness requires a bearer token.
- Tokens are verified against a **configured** JWKS, never one named by the
  token. Issuer, audience, algorithm and expiry are all checked, and the
  algorithm list cannot be configured to include `none` or an HMAC family —
  that is refused by a validator, not by documentation.
- Scopes are required and are checked per action.
- Gateway authentication and host authentication are reported separately and
  are never collapsed. A connected session is not a signed-on user, and the
  API says so in every response.
- A production configuration missing an issuer, a JWKS URL, an audience, a
  destination policy or required scopes **does not start**. It exits 78 with
  every reason listed. The container does the same.

### Destinations

- Deny by default. A caller names a `targetId` from an approved policy
  document; by default it cannot name a host and port at all.
- A policy target with an omitted restriction is a load-time error, because
  an omitted restriction reads as no restriction.
- Every address a hostname resolves to is checked against the target's
  allowed networks, which is what makes DNS rebinding ineffective.
- Cloud metadata and link-local ranges are blocked in every mode, including
  the one that permits private destinations for a lab.

### Transport to the host

- `tls: required` means the certificate **and the hostname** were verified,
  and a connection where either was not is **closed rather than used**. There
  is no fallback to a weaker mode, and no value in the enumeration meaning
  "try TLS and fall back".
- A private CA is supplied per target or gateway-wide. A trust store that is
  missing or unreadable stops startup rather than failing every session later.
- A production target may not be plaintext; the policy loader refuses it.

### Data

- Non-display (password) 3270 fields are redacted once, at the point the
  screen is read, so every path downstream — reads, search, extraction,
  fingerprints, the public snapshot — inherits it. This was once per-caller,
  and leaked.
- Screens are kept out of logs by default, and that default cannot be turned
  off in production.
- Metrics carry no session, user or transaction identifiers.

### Honest limits

These are real and are not mitigated. They are listed because a security
document that only lists strengths is not useful.

- **No mainframe speaking TLS has ever been reached.** TLS is verified against
  a TLS-terminating proxy in front of a real MVS system. The gateway's own
  behaviour is measured; a real host's TLS stack is not.
- **No non-display field on a real host has been exercised.** Redaction is
  verified against the protocol fixture only.
- **Mode B (PostgreSQL, distributed ownership) has no store.** Serialisation
  in standalone mode is process-local, so two gateway processes do not
  serialise against each other. Run one.
- **The approval workflow has no issuing path or UI.** The binding is tested;
  nothing grants an approval.
- **Address selection among several resolved addresses is not configurable.**
  A hostname with both A and AAAA records may be reached at an address the
  host is not listening on. See the known limitations in
  `docs/operations/DEPLOYMENT.md`.
- **No penetration test has been performed**, and no performance or capacity
  figure has been measured. None is published.

## Supported versions

Pre-1.0: the tip of `main` is what is supported. There is no backport branch
and nothing here has been released, so please do not read a version number as
a support commitment.

## Secrets

No secret, certificate or private key belongs in this repository, and none is
in it. The lab generates its own key material at run time into a temporary
directory and the generator refuses to write inside the repository.
