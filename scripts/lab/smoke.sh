#!/usr/bin/env bash
# Bring up a lab target, run the gateway, run the REST walkthrough, tear down.
#
# Prefers the real mainframe when it is reachable, and says which one it used.
# It never claims the protocol fixture is a mainframe.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$HERE"

PY=".venv/bin/python"
RUN_DIR=".verification-scratch"
GATEWAY_PORT="${GATEWAY_PORT:-8080}"
FIXTURE_PORT="${FIXTURE_PORT:-3271}"
MVS_PORT="${MFG_LAB_TN3270_PORT:-3270}"

mkdir -p "$RUN_DIR"

pids=()
cleanup() {
  for pid in "${pids[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}
trap cleanup EXIT

# Which target? A real host if one is answering, otherwise the fixture.
target="lab-protocol-fixture"
kind="the protocol fixture (NOT a mainframe)"
if $PY scripts/lab/probe_tn3270.py --host 127.0.0.1 --port "$MVS_PORT" --timeout 5 >/dev/null 2>&1; then
  target="lab-mvs"
  kind="the Hercules/MVS lab on port $MVS_PORT"
else
  echo "no TN3270 host on 127.0.0.1:$MVS_PORT; starting the protocol fixture on $FIXTURE_PORT"
  $PY lab/protocol-server/tn3270_server.py --port "$FIXTURE_PORT" --scenario normal \
    > "$RUN_DIR/fixture.log" 2>&1 &
  pids+=($!)
  sleep 1
  $PY scripts/lab/probe_tn3270.py --port "$FIXTURE_PORT" --timeout 5
fi

echo
echo "running the walkthrough against: $kind"
echo

set -a
# shellcheck disable=SC1091
. lab/fixtures/gateway.lab.env
set +a
export MFG_PORT="$GATEWAY_PORT"

$PY -m mainframe_gateway > "$RUN_DIR/gateway.log" 2>&1 &
pids+=($!)

for _ in $(seq 1 40); do
  if curl -fsS "http://127.0.0.1:$GATEWAY_PORT/health/live" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

if ! curl -fsS "http://127.0.0.1:$GATEWAY_PORT/health/live" >/dev/null 2>&1; then
  echo "the gateway did not become live; its log follows" >&2
  tail -40 "$RUN_DIR/gateway.log" >&2
  exit 1
fi

$PY scripts/lab/smoke.py --base-url "http://127.0.0.1:$GATEWAY_PORT" --target-id "$target"
