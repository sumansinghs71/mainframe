#!/usr/bin/env bash
# TLS to a host.
#
# A separate stage from `integration.sh` because it needs something more than
# a host: a TLS-terminating proxy in front of one.
#
# It used to need a re-IPL afterwards as well. The first version of the proxy
# opened its upstream connection as soon as the TLS handshake completed, so
# every rejected certificate still cost the host a terminal, and nine of them
# exhausted the lab's seven devices and left the real-host suite failing on
# blank screens. The proxy now opens nothing upstream until the client has
# shown it accepted the certificate. Measured after that change: this stage
# followed immediately by 'make test-integration', no re-IPL, 21 passed.
#
# Like the integration stage, this reports NOT EXECUTED and exits 3 when no
# host is there. It never substitutes anything: `lab/tls-proxy` is a proxy in
# front of a real mainframe, not a stand-in for one.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$HERE"

PORT="${MFG_LAB_TN3270_PORT:-3270}"

if ! .venv/bin/python scripts/lab/probe_tn3270.py --host 127.0.0.1 --port "$PORT" --timeout 10; then
  cat >&2 <<EOF

================================================================
 HOST TLS STAGE: NOT EXECUTED
================================================================

No TN3270 host is answering on 127.0.0.1:$PORT, so no TLS test ran.

These tests terminate TLS in front of a real mainframe and then speak
TN3270 to it. Without the mainframe there is nothing to put the proxy in
front of, and a handshake against the proxy alone would prove only that
the proxy works.

  * Nothing was substituted for the host.
  * No TLS test passed, and none failed; they did not run.
  * This stage must not count as a passing release gate.

To execute it:

    make lab-up
    make test-tls

Exiting 3, to distinguish "not executed" from a failure (1) or a pass (0).

EOF
  exit 3
fi

echo
echo "a TN3270 host is answering on 127.0.0.1:$PORT; running the host TLS suite"
echo "note: this opens connections through a proxy in front of the host."
echo
export MFG_LAB_TN3270_PORT="$PORT"
exec .venv/bin/pytest tests/integration/test_host_tls.py -v -m tls
