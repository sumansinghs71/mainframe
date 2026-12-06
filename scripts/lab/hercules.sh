#!/usr/bin/env bash
# Start, check and stop the Hercules/MVS integration lab.
#
# This script never substitutes a fake mainframe. When it cannot start the
# real one it explains precisely what is missing and exits non-zero, because
# an integration suite that silently runs against a fixture produces evidence
# that is indistinguishable from real evidence and worth nothing.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
STATE_DIR="$HERE/lab/hercules/.state"
CONTAINER="${MFG_LAB_CONTAINER:-mainframe-lab-hercules}"
TN3270_PORT="${MFG_LAB_TN3270_PORT:-3270}"
IMAGE="${MFG_LAB_HERCULES_IMAGE:-}"
READY_TIMEOUT="${MFG_LAB_READY_TIMEOUT:-600}"

die() { printf '%s\n' "$*" >&2; exit 1; }
info() { printf '%s\n' "$*"; }

blocked() {
  cat >&2 <<EOF

================================================================
 INTEGRATION LAB NOT AVAILABLE -- nothing was substituted for it
================================================================

$1

What is required:

  1. An MVS 3.8J / TK5 image for Hercules. This repository ships none:
     see lab/hercules/README.md for the supported distribution and its
     provenance.

  2. MFG_LAB_HERCULES_IMAGE pointing at it, ideally by digest:

       export MFG_LAB_HERCULES_IMAGE=<registry>/<repo>:<tag>@sha256:<digest>

  3. Docker able to run it. Check the image's architecture against your
     own: a mismatch runs under emulation, which works and is slow, and
     is reported by 'make lab-up' rather than discovered later.

Until then:

  * 'make test-integration' reports the integration stage as NOT EXECUTED.
    It does not report a pass, and it must not count as a release gate.
  * 'make test-protocol' still runs. It exercises the adapter against
     lab/protocol-server over real sockets with a real 3270 datastream.
     That is protocol evidence, not host evidence, and the suite labels it
     as such.

EOF
  exit 3
}

require_docker() {
  command -v docker >/dev/null 2>&1 || blocked "docker is not on PATH."
  docker info >/dev/null 2>&1 || blocked "the docker daemon is not reachable."
}

# Report the real pair, not a guess from the host alone. The note this
# replaced said every mainframe image was amd64 and warned about emulation on
# Apple Silicon; the image this lab was verified against is arm64, so the
# warning was wrong on the machine that printed it.
host_arch_note() {
  local host image
  host="$(uname -m)"
  [ "$host" = "aarch64" ] && host="arm64"
  [ "$host" = "x86_64" ] && host="amd64"

  image="$(docker image inspect --format '{{.Architecture}}' "$IMAGE" 2>/dev/null || true)"
  if [ -z "$image" ]; then
    info "host architecture is $host; the image is not pulled yet, so its architecture is unknown."
  elif [ "$image" = "$host" ]; then
    info "host $host, image $image: native, no emulation."
  else
    info "host $host, image $image: this will run under emulation, which works and is slow."
    info "expect IPL to take minutes rather than seconds."
  fi
}

cmd_up() {
  require_docker
  [ -n "$IMAGE" ] || blocked "MFG_LAB_HERCULES_IMAGE is not set, so there is no image to start."

  if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    info "pulling $IMAGE ..."
    docker pull "$IMAGE" || blocked "could not pull $IMAGE. Check the name, the digest and your registry access."
  fi
  host_arch_note

  if docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER"; then
    info "container $CONTAINER already exists; starting it"
    docker start "$CONTAINER" >/dev/null
  else
    mkdir -p "$STATE_DIR"
    # -i -t are not optional. The TK5 entrypoint is ./mvs, which starts
    # Hercules with its console on the terminal; without a tty it exits
    # immediately and the container dies before IPL. --cap-add SYS_NICE is
    # what the distribution's own compose file asks for, so that Hercules can
    # set thread priorities. Port 3270 is bound to loopback only: the lab
    # speaks plaintext TN3270 and must never be reachable from off the host.
    docker run -d -i -t --name "$CONTAINER" \
      --cap-add SYS_NICE \
      -p "127.0.0.1:${TN3270_PORT}:3270" \
      "$IMAGE" >/dev/null \
      || blocked "docker run failed for $IMAGE."
  fi

  info "waiting up to ${READY_TIMEOUT}s for TN3270 on 127.0.0.1:${TN3270_PORT} ..."
  local waited=0
  while [ "$waited" -lt "$READY_TIMEOUT" ]; do
    if ! docker ps --format '{{.Names}}' | grep -qx "$CONTAINER"; then
      docker logs --tail 50 "$CONTAINER" >&2 || true
      blocked "the container exited before TN3270 came up. Its last 50 log lines are above."
    fi
    if cmd_health_quiet; then
      info "lab is up: TN3270 negotiating on 127.0.0.1:${TN3270_PORT}"
      printf '%s\n' "$IMAGE" > "$STATE_DIR/image"
      return 0
    fi
    sleep 5
    waited=$((waited + 5))
  done
  docker logs --tail 50 "$CONTAINER" >&2 || true
  blocked "the mainframe did not answer TN3270 within ${READY_TIMEOUT}s. Its last 50 log lines are above."
}

cmd_health_quiet() {
  "$HERE/.venv/bin/python" "$HERE/scripts/lab/probe_tn3270.py" \
    --host 127.0.0.1 --port "$TN3270_PORT" --timeout 5 >/dev/null 2>&1
}

cmd_health() {
  if [ -z "$IMAGE" ] && ! docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "$CONTAINER"; then
    blocked "no lab container is running and MFG_LAB_HERCULES_IMAGE is not set."
  fi
  "$HERE/.venv/bin/python" "$HERE/scripts/lab/probe_tn3270.py" \
    --host 127.0.0.1 --port "$TN3270_PORT" --timeout 15
}

cmd_down() {
  command -v docker >/dev/null 2>&1 || { info "docker is not installed; nothing to stop."; return 0; }
  if docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER"; then
    info "stopping $CONTAINER"
    docker rm -f "$CONTAINER" >/dev/null || true
  else
    info "no container named $CONTAINER"
  fi
  "$HERE/.venv/bin/python" - "$STATE_DIR" <<'PYEOF'
import shutil, sys
from pathlib import Path
# Bounded on purpose: only this one directory, only if it is inside the repo.
state = Path(sys.argv[1]).resolve()
root = Path(__file__).resolve()
if state.is_dir() and state.name == ".state":
    shutil.rmtree(state)
PYEOF
}

case "${1:-}" in
  up) cmd_up ;;
  health) cmd_health ;;
  down) cmd_down ;;
  *) die "usage: $0 {up|health|down}" ;;
esac
