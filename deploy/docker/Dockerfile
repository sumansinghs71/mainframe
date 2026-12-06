# The gateway, as a container.
#
# Two stages, so that the image that runs has no build tooling, no uv and no
# test dependencies in it. Built and run before this file was committed: see
# docs/testing/VERIFICATION.md.
#
#     docker build -f deploy/docker/Dockerfile -t mainframe-gateway:dev .
#
# Build context is the repository root, because the build needs pyproject.toml
# and src/.

# --------------------------------------------------------------------- builder
FROM python:3.13-slim-bookworm AS builder

# uv by digest rather than by tag. A build that silently changes its own
# toolchain is a build whose output nobody can account for.
COPY --from=ghcr.io/astral-sh/uv:0.9.9 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /build

# Dependencies first, and on their own layer: they change far less often than
# the source, and a source edit should not re-resolve the world.
COPY pyproject.toml README.md ./
COPY src/mainframe_gateway/__init__.py src/mainframe_gateway/__init__.py
RUN uv venv /opt/venv && VIRTUAL_ENV=/opt/venv uv pip install --no-cache .

COPY src/ src/
RUN VIRTUAL_ENV=/opt/venv uv pip install --no-cache --no-deps .

# --------------------------------------------------------------------- runtime
FROM python:3.13-slim-bookworm AS runtime

LABEL org.opencontainers.image.title="mainframe-gateway" \
      org.opencontainers.image.description="Authenticated TN3270/TN3270E terminal automation over REST." \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/sumansinghs71/mainframe"

# A fixed uid, so a mounted trust store or policy file can be made readable to
# it without guessing. Not root: the gateway opens outbound sockets and spawns
# worker processes, and needs nothing else.
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin gateway

COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    # The terminal library installs a FileHandler on a relative path unless
    # this is the empty string, and at debug level that logger emits screen
    # contents. The adapter and the worker supervisor both set it; it is set
    # here as well so that nothing in this image can write a tnz.log.
    TNZ_LOGGING="" \
    # Listen on every interface: inside a container the only thing that makes
    # it reachable is the port publication, and 127.0.0.1 would make it
    # reachable by nothing at all. The default outside a container stays
    # loopback.
    MFG_HOST=0.0.0.0 \
    MFG_PORT=8080

USER gateway
WORKDIR /home/gateway

EXPOSE 8080

# Liveness, not readiness: readiness depends on configuration the image does
# not have, and an orchestrator should use /health/ready itself rather than
# inheriting a judgement from here. Deliberately does not touch a mainframe.
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys;\
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health/live', timeout=2).status == 200 else 1)"]

# No shell form, so signals reach the process. An orchestrator's SIGTERM has
# to arrive at the gateway: its shutdown stops every worker, and a worker left
# behind is a terminal left open on a mainframe.
ENTRYPOINT ["python", "-m", "mainframe_gateway"]
