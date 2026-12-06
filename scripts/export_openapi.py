"""Write the application's OpenAPI document to a file.

The document is generated from the running application and never hand-edited,
so `make openapi` followed by a clean `git diff` is the proof that the
committed contract is the contract the server serves.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    from mainframe_gateway.api.app import create_app
    from mainframe_gateway.config.settings import Settings

    destination = Path(argv[1]) if len(argv) > 1 else Path("docs/api/openapi.json")
    # A fixed configuration, so the document does not vary with the
    # environment it happened to be generated in. Development endpoints are
    # excluded for the same reason: they do not exist in production.
    app = create_app(Settings(dev_auth_enabled=False, environment="development"))
    document = app.openapi()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
