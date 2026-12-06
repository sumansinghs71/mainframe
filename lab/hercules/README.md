# The Hercules / MVS 3.8J lab

This is the integration environment. `make test-integration` runs against
this and nothing else; `lab/protocol-server` is a protocol fixture and is
never accepted in its place.

## What this repository does and does not ship

It ships the compose file, the configuration and the health checks. It ships
**no operating-system image**. MVS 3.8J is public-domain IBM software, but the
TK5 distribution is a curated package with its own terms and its own
provenance, and redistributing somebody's build inside an unrelated project is
not something to do casually. You fetch it; this repository drives it.

## The supported image

| | |
|---|---|
| Distribution | MVS/CE or TK5 (MVS 3.8J), as packaged for Hercules |
| Reference | `https://github.com/patrickraths/MVS-TK5` |
| Architecture | the published container images are `linux/amd64` |
| TN3270 port | 3270 inside the container, published to 127.0.0.1:3270 |

Record the exact version you used in `docs/testing/VERIFICATION.md` when you
produce integration evidence. "TK5" is not a version.

## Apple Silicon and other arm64 hosts

Hercules itself builds and runs natively on arm64, but the published TK5
container images are amd64. Docker will run them under emulation, which works
and is slow: expect IPL to take minutes rather than seconds, and set the
readiness timeout accordingly.

If emulation is unavailable, `make lab-up` says so and stops. It does not
substitute anything.

## Getting the image

Pick one and set `MFG_LAB_HERCULES_IMAGE` to it:

```bash
# Option 1: a published TK5 container image you have chosen and reviewed.
export MFG_LAB_HERCULES_IMAGE=<registry>/<repository>:<tag>@sha256:<digest>

# Option 2: build locally from the TK5 distribution you downloaded yourself.
#   1. Download TK5 from the reference above.
#   2. Unpack it into lab/hercules/images/tk5/ (git-ignored).
#   3. docker build -t mainframe-lab/tk5:local lab/hercules
export MFG_LAB_HERCULES_IMAGE=mainframe-lab/tk5:local
```

Pin a digest where the registry publishes one. A tag is not a version.

## Why `make lab-up` fails instead of falling back

A test suite that quietly swaps a real host for a fake one produces evidence
that looks identical to real evidence and means nothing. So the failure is
loud, names what is missing, and prints the commands that would fix it.
