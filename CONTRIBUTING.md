# Contributing

Thank you for looking. This project is a gateway to systems of record, so the
bar is less "does it work" and more "what exactly do we know about it".

## The one rule that is really a rule

**Never claim something works because it compiles.** Every claim in this
repository is written at one of four levels, and a pull request that moves a
claim up a level has to carry the evidence with it:

| Claim | Earned by |
|---|---|
| **written** | the code exists |
| **builds** | it imports and starts, and the contract it publishes is the one it serves |
| **tested** | automated tests exercised it against a real socket or a real process |
| **verified** | it ran against a real host operating system over TN3270 |

So: no test that passes by substituting a fixture for the thing under test, no
stage reported as passing when it did not run, no sample output presented as
observed, and no benchmark that was not measured. `make verify` writes that
judgement to `verification-report.json`, and a stage it records as
`not_executed` is neither a pass nor a failure — it does not count towards a
release gate. Keep it that way.

`docs/testing/TEST_MATRIX.md` is the authority on what is at which level.
Update it in the same commit as the work, not afterwards.

## Before you open a pull request

```bash
make install
```

```bash
make lint typecheck test
```

```bash
make verify
```

`make verify` runs every layer that can run without a mainframe and writes the
report. If you have the lab up, it runs the real-host stage too; if you do
not, it says so rather than skipping quietly.

If you changed the API surface:

```bash
make openapi
```

and commit the result. CI fails on a stale `docs/api/openapi.json`, because a
published contract that drifts from the application is worse than none.

### The lab

The integration suite needs a real MVS system over TN3270.
`lab/hercules/README.md` explains how to supply one. **This repository ships
no operating-system image and will not redistribute one** — licensing is
yours to confirm.

```bash
make lab-up && make test-integration
```

The TLS suite stands up a TLS-terminating proxy in front of that same lab and
generates its own key material at run time:

```bash
make test-tls
```

It consumes host terminals, of which the lab has seven. Run it before the
integration suite rather than after, or give the lab a moment to free them.

## What a good change looks like

**A fix comes with a test that fails without it.** The TLS work is the model:
the test was written, it passed against the broken code, the certificate was
reissued for the wrong hostname, and the test then failed — which is what
established that there was a defect at all rather than a theory about one.

**New fields, classes and affordances must be constructed by something.**
Three of the bugs in this project's own table are the same mistake: a thing
declared and never wired up, with tests covering only the parts that existed.
`trustStore` sat in the policy model for weeks being used by nothing. If you
add a knob, add the test that proves turning it does something.

**Security controls fail closed, and say which control failed.** A connection
that did not verify what it promised is closed, not used. An error code is
better than a generic timeout: `TLS_HANDSHAKE_FAILED` is not `CONNECT_TIMEOUT`
and callers act on the difference.

**Comments explain the decision, not the syntax.** The useful ones here record
why an option was rejected, or what was measured. A comment that promises
behaviour nothing implements is a defect.

### Things that will be sent back

- A credential, token, certificate, private key or real enterprise mainframe
  address anywhere in the tree.
- TLS verification disabled, anywhere, to make something pass.
- An arbitrary JWT issuer or a JWKS location taken from a token.
- A production function that returns an artificial success.
- A retry of an action whose outcome is unknown. Once an AID is on the wire,
  "we did not see a reply" is not evidence the host did not act.
- A log line with an unredacted credential or an unredacted screen in it.

## Style and tooling

Ruff formats and lints; mypy runs in strict mode over `src`. Both are in
`make lint typecheck` and both are enforced in CI. Python 3.12+, and the test
matrix runs 3.12 and 3.13 because `pyproject.toml` claims both.

Tests are named as sentences about behaviour —
`test_an_aid_carries_field_data_to_the_host_and_the_host_erases_it` — because
the name is what you read when it fails at three in the morning.

## Commits

One logical change per commit, with a message whose subject says what changed
and whose body says why, and what was run to establish it.

Commits carry the author's name and nobody else's: no attribution trailer for
any tool, and no mention of a tool in a commit message, a code comment, a
document or a pull request body.

## Reporting a vulnerability

Not here. `SECURITY.md` — private vulnerability reporting, and please do not
open a public issue first.
