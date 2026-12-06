"""Run every verification layer and write a machine-readable report.

The report distinguishes four claims, because they are not the same claim:

  written    the code exists
  builds     it imports, starts, and the contract it publishes is the one it serves
  tested     automated tests exercised it against a real socket or a real process
  verified   it ran against a real host operating system over TN3270

A stage that cannot run is recorded as ``not_executed`` with the reason. It is
never recorded as passing, and ``release_gates`` reports it as unmet. There is
no flag to make a missing mainframe look like a present one.
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
PY = str(ROOT / ".venv" / "bin" / "python")
PYTEST = [PY, "-m", "pytest", "-q", "-p", "no:randomly"]

#: name, argv, what a pass actually demonstrates.
STAGES: tuple[tuple[str, list[str], str], ...] = (
    ("lint", [PY, "-m", "ruff", "check", "."], "style and a set of security lint rules"),
    ("format", [PY, "-m", "ruff", "format", "--check", "."], "formatting is as committed"),
    ("typecheck", [PY, "-m", "mypy", "src"], "the shipped package type-checks under strict mode"),
    ("unit", [*PYTEST, "tests/unit"], "coordinates, keys, lifecycle and framing in isolation"),
    (
        "security",
        [*PYTEST, "tests/security"],
        "token verification, SSRF, DNS rebinding and destination policy refusals",
    ),
    (
        "protocol",
        [*PYTEST, "tests/protocol"],
        "the adapter against a real TN3270E socket -- not a real host",
    ),
    ("api", [*PYTEST, "tests/api"], "the REST surface end to end, through a worker process"),
    (
        "contract",
        [*PYTEST, "tests/contract"],
        "the committed OpenAPI document is the one the application serves",
    ),
    (
        "resilience",
        [*PYTEST, "tests/resilience"],
        "killed workers, expired leases, fencing and unknown outcomes",
    ),
    (
        "concurrency",
        [*PYTEST, "tests/concurrency"],
        "serial execution per session and independence between sessions",
    ),
    (
        "integration",
        [str(ROOT / "scripts" / "lab" / "integration.sh")],
        "a real host operating system over TN3270",
    ),
    (
        "host_tls",
        [str(ROOT / "scripts" / "lab" / "tls.sh")],
        "TLS to a host: a real handshake, and a refusal for each way it can be wrong",
    ),
)

#: The gates the brief sets, and the stages each one needs.
RELEASE_GATES: dict[str, tuple[str, ...]] = {
    "phase1_foundation": ("lint", "format", "typecheck", "unit", "api", "contract"),
    "phase2_real_terminal_execution": ("integration",),
    "phase3_security": ("security",),
    "phase4_reliability_and_state": ("resilience", "concurrency"),
    # Not in the original four. Added because "TLS is implemented" and "TLS
    # verifies what it claims to" turned out to be different statements, and
    # the second one has a gate now.
    "transport_security_to_the_host": ("host_tls",),
}


def run(name: str, argv: list[str], proves: str, *, timeout: int) -> dict[str, Any]:
    started = time.monotonic()
    try:
        completed = subprocess.run(
            argv, cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        return {
            "stage": name,
            "status": "failed",
            "proves": proves,
            "detail": f"timed out after {timeout}s",
            "durationSeconds": round(time.monotonic() - started, 2),
        }
    except FileNotFoundError as exc:
        return {
            "stage": name,
            "status": "not_executed",
            "proves": proves,
            "detail": str(exc),
            "durationSeconds": 0.0,
        }

    tail = (completed.stdout or completed.stderr).strip().splitlines()
    # Exit code 3 is this repository's "did not run", used by the lab scripts
    # so that a missing mainframe cannot be mistaken for a pass or a failure.
    status = {0: "passed", 3: "not_executed"}.get(completed.returncode, "failed")
    return {
        "stage": name,
        "status": status,
        "proves": proves,
        "exitCode": completed.returncode,
        "detail": "\n".join(tail[-12:]),
        "durationSeconds": round(time.monotonic() - started, 2),
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(ROOT / "verification-report.json"))
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument(
        "--skip",
        action="append",
        default=[],
        help="stage to leave out; it is recorded as not_executed, never as passed",
    )
    args = parser.parse_args(argv[1:])

    results: list[dict[str, Any]] = []
    for name, stage_argv, proves in STAGES:
        if name in args.skip:
            results.append(
                {
                    "stage": name,
                    "status": "not_executed",
                    "proves": proves,
                    "detail": "skipped on the command line",
                    "durationSeconds": 0.0,
                }
            )
            print(f"  {name:<12} NOT EXECUTED (skipped)")
            continue
        print(f"  {name:<12} running...", flush=True)
        result = run(name, stage_argv, proves, timeout=args.timeout)
        results.append(result)
        print(f"  {name:<12} {result['status'].upper()}")

    by_name = {r["stage"]: r for r in results}
    gates = {
        gate: {
            "met": all(by_name[s]["status"] == "passed" for s in stages),
            "stages": {s: by_name[s]["status"] for s in stages},
        }
        for gate, stages in RELEASE_GATES.items()
    }

    report = {
        "schemaVersion": 1,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "claimLevels": {
            "written": "the code exists",
            "builds": "it imports and starts, and publishes the contract it serves",
            "tested": "automated tests exercised it against a real socket or process",
            "verified": "it ran against a real host operating system over TN3270",
        },
        "stages": results,
        "releaseGates": gates,
        "summary": {
            "passed": sum(1 for r in results if r["status"] == "passed"),
            "failed": sum(1 for r in results if r["status"] == "failed"),
            "notExecuted": sum(1 for r in results if r["status"] == "not_executed"),
        },
        "highestClaimSupported": (
            "verified"
            if by_name["integration"]["status"] == "passed"
            else "tested (no real host has been reached; see the integration stage)"
        ),
    }

    Path(args.output).write_text(json.dumps(report, indent=2) + "\n")
    print(f"\nwrote {args.output}")
    print(
        f"passed={report['summary']['passed']} "
        f"failed={report['summary']['failed']} "
        f"notExecuted={report['summary']['notExecuted']}"
    )
    for gate, state in gates.items():
        print(f"  gate {gate}: {'MET' if state['met'] else 'NOT MET'}")
    print(f"highest claim supported: {report['highestClaimSupported']}")

    # A failure fails. A stage that did not run does not fail the command, and
    # does not count towards a gate either -- the report says which.
    return 1 if report["summary"]["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
