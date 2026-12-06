# Changelog

Nothing here has been released. Until there is a tag, the tip of `main` is
what exists, and this file records what changed and — more usefully — what
level of claim each change reached. "written", "builds", "tested" and
"verified" mean four different things; `docs/testing/TEST_MATRIX.md` is the
authority and `docs/testing/VERIFICATION.md` carries the evidence.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## Unreleased

### Added

- **TLS to a mainframe, enforced.** `tls: required` now means the certificate
  **and** the hostname were verified; a connection where either was not is
  closed rather than used, and reports 502 `TLS_HANDSHAKE_FAILED` with
  `retrySafe: false` — an error code that had been declared since the first
  commit and raised by nothing.
  **tested** against a TLS-terminating proxy in front of the real MVS lab
  (`tests/integration/test_host_tls.py`, 7 tests). No mainframe speaking TLS
  has been reached.
- `trustStore`, per target and gateway-wide (`MFG_HOST_TLS_TRUST_STORE`), for
  a private CA. A bundle that is missing or unreadable stops startup instead
  of failing every session later, and a bundle on a target that is not
  `required` is a load error rather than a value that does nothing.
- **A container image and a compose stack**, `deploy/docker` and
  `deploy/compose`. **run**: the image was built, started, and used to drive
  the real mainframe from inside a container.
- `tests/unit/test_lost_session_classification.py`: the `seslost` triple is
  classified by the exception's type rather than by matching text in its
  message, with the negative half — a refused connection is not a TLS failure
  — tested too.
- **A startup-refusal suite**, `tests/security/test_startup_refusal.py`: six
  tests that run `python -m mainframe_gateway` as a real process and assert it
  exits 78 (`EX_CONFIG`) with every objection listed, rather than serving an
  unsafe production configuration.
- **CI**, `.github/workflows/verify.yml`: lint, types and every test layer on
  Python 3.12 and 3.13; the published OpenAPI contract diffed against the
  application; the image built and asked to refuse a production configuration.
  The two stages that need a mainframe are recorded as not executed, named in
  the run summary, and do not count towards a gate — a green tick here is not
  evidence about a host operating system. **written**: no run on a GitHub
  runner yet.
- `lab/tls-proxy`, which terminates TLS in front of the plaintext lab and
  generates its own CA and leaf certificates at run time into a temporary
  directory. The generator refuses to write inside the repository.
- `SECURITY.md`, `CONTRIBUTING.md`, this file, and
  `docs/operations/DEPLOYMENT.md` — the runbook, with the configuration that
  matters, what to alert on, and the known limitations.
- **The real-host integration suite**, `tests/integration/test_real_host.py`:
  21 tests against MVS 3.8J under Hercules, which took the terminal path to
  **verified** on 2026-12-06. Among them, the strongest available proof that
  the gateway is driving a host and not a model of one: it types into a field,
  presses an AID, and the host erases what it typed.
- `lab/hercules/compose.yaml`, so the integration environment is described in
  the repository rather than in somebody's shell history.

### Changed

- `waitForText` now reports `applicationVerified: true` when its predicate
  held. It returned `None` where `waitForCondition` with a single text
  predicate returned `True`, which contradicted `ExecutionResult`'s own
  documentation; the three waiting actions are now pinned against each other
  by a test. Found by the real host.
- A TLS target is connected to by name and a plaintext target by its resolved,
  checked address. Deliberate, and argued in `ConnectionSpec`'s docstring: a
  certificate a trusted CA issued for that exact name is a stronger control
  than an address with no identity check, and plaintext has nothing but the
  address check.
- The default `pytest` invocation excludes the `integration` and `tls` markers,
  so `pytest` with no arguments cannot appear to pass a stage that needs a
  mainframe.
- `lab/hercules/README.md` records the image digest it was actually run
  against, and no longer describes a Dockerfile that does not exist or an
  architecture that was not used.

### Fixed

- **`tls: required` accepted a certificate issued for the wrong hostname.**
  The terminal library sets `check_hostname` from `SESSION_SSL_VERIFY`, which
  nothing was setting, so verification stopped at the chain. Established by
  reverting the fix: the gateway returned **201 READY** with
  `certificateVerified: true, hostnameVerified: false` and served real
  mainframe screens from a host whose certificate named
  `other.lab.invalid`.
- **A refused certificate was reported as `CONNECT_TIMEOUT`.** The handshake
  fails inside an asyncio callback, so the `ssl.SSLError` never reaches the
  call site and arrived as the reason the session was lost, where it was
  classified as an ordinary connection failure. A caller told
  `CONNECT_TIMEOUT` retries, and a certificate does not improve on retry.
  Found while capturing the evidence for `docs/testing/VERIFICATION.md`, not
  by a failing test: the assertion accepted either code.
- The TLS proxy opened a connection upstream as soon as its handshake
  completed, so a client that then rejected the certificate still cost the lab
  one of its seven terminals. It now waits to see whether the client walks
  away first.
- The TLS proxy fixture silently honoured only the first certificate when a
  test started it twice — the second process cannot bind the port the first
  holds, and the readiness probe succeeded against the first. A capture
  harness written against it reported two rejected certificates as **201
  READY**. The fixture now refuses the second start and says why.

### Not done, and listed so it is not mistaken for done

- No mainframe speaking TLS, no application logon, and no non-display field on
  a real host.
- Mode B (PostgreSQL, distributed ownership) has no store. Run one process.
- No Helm chart: nothing here has a Kubernetes cluster to test one against,
  and an untested chart is not a deliverable.
- No penetration test, and no measured throughput, latency or capacity figure.
  None is published.

## 2026-12-05

Four commits, before this file existed: the terminal library read and
documented before an adapter was written against it; a request reaching a real
terminal and returning what was observed; concurrency and worker-kill
resilience, with the defects that found; and the first real mainframe, with
the four things it disagreed with.
