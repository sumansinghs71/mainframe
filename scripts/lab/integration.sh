#!/usr/bin/env bash
# Real-host integration tests.
#
# The only acceptable target is a genuine host operating system over TN3270.
# When one is not reachable this reports NOT EXECUTED and exits 3 -- never 0,
# because a stage that did not run must not count as a passing release gate,
# and never a fallback to the protocol fixture, because evidence from a
# fixture is not integration evidence.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$HERE"

PORT="${MFG_LAB_TN3270_PORT:-3270}"

if ! .venv/bin/python scripts/lab/probe_tn3270.py --host 127.0.0.1 --port "$PORT" --timeout 10; then
  cat >&2 <<EOF

================================================================
 INTEGRATION STAGE: NOT EXECUTED
================================================================

No TN3270 host is answering on 127.0.0.1:$PORT, so no real-host test ran.

This is reported, not worked around. Specifically:

  * Nothing was substituted for the mainframe.
  * No integration test passed, and none failed; they did not run.
  * This stage must not count as a passing release gate.

To execute it:

    make lab-up        # read lab/hercules/README.md first: you supply the image
    make lab-health
    make test-integration

Exiting 3, to distinguish "not executed" from a failure (1) or a pass (0).

EOF
  exit 3
fi

echo
echo "a TN3270 host is answering on 127.0.0.1:$PORT; running the real-host suite"
echo
export MFG_LAB_TN3270_PORT="$PORT"
exec .venv/bin/pytest tests/integration -v -m integration
