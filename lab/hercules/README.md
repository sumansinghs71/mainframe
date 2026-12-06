# The Hercules / MVS 3.8J lab

This is the integration environment. `make test-integration` runs against
this and nothing else; `lab/protocol-server` is a protocol fixture and is
never accepted in its place.

## What this repository does and does not ship

It ships `compose.yaml`, the start/health/stop script behind `make lab-up`,
and the real-host suite in `tests/integration`.

It ships **no operating-system image, and no Dockerfile that builds one.**
MVS 3.8J is public-domain IBM software, but a TK5 distribution is a curated
package with its own terms and its own provenance, and redistributing
somebody's build inside an unrelated project is not something to do casually.
You supply the image; this repository drives it.

(An earlier version of this file offered a `docker build lab/hercules` option.
There was no Dockerfile behind it. Writing one would mean either unpacking a
distribution this repository may not carry, or shipping a build nobody here
could test -- so the option is gone rather than left as an instruction that
fails.)

## What the evidence was produced against

Recorded because "TK5" is not a version, and a result that does not say which
system produced it is not evidence. `docs/testing/VERIFICATION.md` holds the
full record; this is the image itself.

| | |
|---|---|
| Image | `praths/mvs-tk5` |
| Digest | `sha256:acd4520773523da72705b7d0d32091dd1fa2b525198b792e42c530d2fffc97a8` |
| Architecture | **`linux/arm64`** |
| Published | 2025-03-04, 13 layers, 859 MB |
| Entrypoint | `./mvs` |
| TN3270 port | 3270 in the container, published to 127.0.0.1:3270 |
| Reported by the host | Hercules `4.8.0.11457-SDL-DEV-g23fb544f-modified`, `MVS 3.8j Level 8505`, TK5 Update 4 |

Pin a digest. A tag is not a version.

## Architecture: check, do not assume

An earlier version of this file stated that the published TK5 container images
are `linux/amd64` and that Apple Silicon therefore needs emulation. That is
wrong for the image above, which is arm64 and runs natively on this machine --
and the claim had been written into the troubleshooting table, the project
notes and the startup script's own output, where it would have sent somebody
hunting an emulation problem that does not exist.

`make lab-up` now reads the architecture out of the pulled image and reports
the real pair, for example:

```
host arm64, image arm64: native, no emulation.
```

A mismatch is reported as a mismatch, with the warning that IPL will take
minutes rather than seconds. Nothing infers one from `uname` alone.

## Running it

```bash
export MFG_LAB_HERCULES_IMAGE=<registry>/<repo>:<tag>@sha256:<digest>
make lab-up        # pulls, starts, waits for TN3270, reports the architecture
make lab-health
make test-integration
```

`compose.yaml` does the same thing if you prefer it, and carries the same two
settings that are easy to leave out:

- **`stdin_open` and `tty`.** The TK5 entrypoint starts Hercules with its
  console on the terminal. Without a tty it exits immediately and the
  container dies before IPL -- a port that never opens, and no error anywhere
  that mentions a tty. This cost an afternoon.
- **`cap_add: SYS_NICE`**, which the distribution's own compose file asks for.

`make lab-up` waits for the port. The port is not the system: TN3270 answers
while MVS is still IPLing, and VTAM is only ready when the console says so.

```bash
docker logs mainframe-lab-hercules | grep -E 'IST020I|IKT005I'
# IST020I  VTAM INITIALIZATION COMPLETE
# IKT005I TCAS IS INITIALIZED
```

The suite does not need TCAS -- it never logs on -- but it does need VTAM,
because VTAM is what answers the terminal.

## Seven terminals, and one way to spoil them

This distribution defines seven VTAM 3270 devices, `00C0` through `00C6`.
Hercules gives each connection the next free one, and prints its number on the
screen it draws, which is how `tests/integration` proves two sessions got
different terminals rather than inferring it.

A device whose session ends while **no host application owns it** is handed
out again clean. A device that has been handed to an application -- by a VTAM
`LOGON`, for instance -- keeps that session across disconnects, and no 3270
client can take it back. Clear does not. Reconnecting does not. The suite
therefore never issues a `LOGON`, and `tests/integration/conftest.py::anchor`
fails loudly, naming the fix, if it is given a terminal in that state:

```bash
make lab-down && make lab-up      # a re-IPL is the reset
```

## Why `make lab-up` fails instead of falling back

A test suite that quietly swaps a real host for a fake one produces evidence
that looks identical to real evidence and means nothing. So the failure is
loud, names what is missing, and prints the commands that would fix it.
`make test-integration` exits 3 for "not executed", which is neither a pass
nor a failure, and `make verify` records it that way.
