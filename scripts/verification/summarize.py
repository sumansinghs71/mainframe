"""Render a verification report as Markdown, for a CI run summary.

Separate from the workflow because a twenty-line Python program embedded in a
YAML heredoc is a program nobody can run, and this one has a job to do: make
sure a green tick cannot be mistaken for "verified against a real host". The
stages that did not run are named, with the reason, in the same table as the
ones that passed.

    python scripts/verification/summarize.py verification-report.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

#: What each status is called in the table. "not executed" is spelled out
#: rather than left as an enum value, because this is read by people deciding
#: whether to trust the run.
LABELS = {
    "passed": "passed",
    "failed": "**FAILED**",
    "not_executed": "not executed",
}

NOT_EXECUTED_NOTE = (
    "> These stages did not run here: {stages}. They need a real MVS system "
    "reached over TN3270, which this repository ships no image for and will "
    "not redistribute. They are recorded as not executed, they do not count "
    "towards any release gate, and nothing was substituted for them. A green "
    "run of this workflow is not evidence about a host operating system."
)


def render(report: dict[str, Any], *, title: str) -> str:
    lines: list[str] = [f"## {title}", ""]
    summary = report.get("summary", {})
    lines.append(
        f"**{summary.get('passed', 0)} passed, {summary.get('failed', 0)} failed, "
        f"{summary.get('notExecuted', 0)} not executed.**"
    )
    lines.append("")

    lines += ["| Stage | Status | What a pass demonstrates |", "|---|---|---|"]
    for stage in report.get("stages", []):
        status = LABELS.get(stage.get("status", ""), stage.get("status", "?"))
        lines.append(f"| `{stage.get('stage')}` | {status} | {stage.get('proves', '')} |")

    gates = report.get("releaseGates", {})
    if gates:
        lines += ["", "| Release gate | |", "|---|---|"]
        for gate, state in gates.items():
            lines.append(f"| `{gate}` | {'MET' if state.get('met') else 'NOT MET'} |")

    lines += [
        "",
        f"Highest claim this run supports: **{report.get('highestClaimSupported', 'unknown')}**",
        "",
    ]

    absent = [s["stage"] for s in report.get("stages", []) if s.get("status") == "not_executed"]
    if absent:
        lines.append(NOT_EXECUTED_NOTE.format(stages=", ".join(f"`{name}`" for name in absent)))

    environment = report.get("environment", {})
    if environment:
        lines += [
            "",
            f"<sub>{environment.get('platform', '')} · "
            f"{environment.get('machine', '')} · "
            f"Python {environment.get('python', '')}</sub>",
        ]

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("usage: summarize.py <verification-report.json> [title]", file=sys.stderr)
        return 64

    path = Path(args[0])
    title = args[1] if len(args) > 1 else "Verification"

    if not path.is_file():
        # Not an error: a run that failed before writing a report still wants a
        # summary, and this is the honest one.
        print(f"## {title}\n\nNo report was written: verification did not get that far.")
        return 0

    try:
        report = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        print(f"## {title}\n\nThe report at `{path}` is not valid JSON: {exc}")
        return 0

    print(render(report, title=title), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
