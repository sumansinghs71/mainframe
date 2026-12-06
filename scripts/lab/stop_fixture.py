"""Stop the background protocol fixture started by `make fixture-up`."""

from __future__ import annotations

import os
import signal
from pathlib import Path

PID_FILE = Path(__file__).resolve().parent.parent.parent / ".verification-scratch" / "fixture.pid"


def main() -> int:
    if not PID_FILE.is_file():
        print("no fixture pid file; nothing to stop")
        return 0
    try:
        pid = int(PID_FILE.read_text().strip())
    except ValueError:
        print(f"{PID_FILE} does not contain a pid")
        PID_FILE.unlink(missing_ok=True)
        return 0
    try:
        os.kill(pid, signal.SIGTERM)
        print(f"stopped fixture pid {pid}")
    except ProcessLookupError:
        print(f"fixture pid {pid} was already gone")
    except PermissionError:
        print(f"not permitted to stop pid {pid}")
        return 1
    PID_FILE.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
