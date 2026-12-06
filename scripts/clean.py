"""Remove build caches and scratch output.

Written in Python rather than as a shell one-liner so the set of paths it will
delete is a literal list in source, bounded to this repository, and reviewable.
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: Exactly what may be removed. Nothing is computed from an environment
#: variable, and nothing outside the repository root is touched.
CACHE_DIRS = (".mypy_cache", ".ruff_cache", ".pytest_cache", ".verification-scratch")
CACHE_FILES = (".coverage",)


def main() -> int:
    removed: list[str] = []

    for name in CACHE_DIRS:
        path = ROOT / name
        if path.is_dir():
            shutil.rmtree(path)
            removed.append(name)

    for name in CACHE_FILES:
        path = ROOT / name
        if path.is_file():
            path.unlink()
            removed.append(name)

    pycache = 0
    for path in ROOT.rglob("__pycache__"):
        if ".venv" in path.parts or ".git" in path.parts:
            continue
        if path.is_dir() and path.is_relative_to(ROOT):
            shutil.rmtree(path)
            pycache += 1

    print(  # noqa: T201
        f"removed {len(removed)} cache path(s) and {pycache} __pycache__ director(ies)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
