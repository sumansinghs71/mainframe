"""Run the gateway.

Configuration is validated before a port is opened: a production deployment
missing an issuer, an audience or a destination policy fails to start rather
than serving with a security control turned into a no-op.
"""

from __future__ import annotations

import logging
import sys


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    from mainframe_gateway.api.app import create_app
    from mainframe_gateway.config.settings import ConfigurationError, get_settings

    del argv
    try:
        settings = get_settings()
        settings.assert_usable()
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)  # noqa: T201 - the message is the point
        return 78  # EX_CONFIG
    except Exception as exc:  # noqa: BLE001
        print(f"configuration is invalid: {exc}", file=sys.stderr)  # noqa: T201
        return 78

    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
