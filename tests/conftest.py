"""Shared fixtures.

The protocol fixture server runs in its own thread with its own event loop,
and the adapter runs in the test's thread. That separation is required, not
tidy: the TNZ object drives an event loop with ``run_until_complete``, so it
cannot share a thread with a running asyncio server.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import socket
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load_fixture_module() -> Any:
    """Import lab/protocol-server/tn3270_server.py by path.

    The directory is hyphenated because the repository layout says so, which
    makes it not importable as a package. Registering the module in
    ``sys.modules`` before executing it is required for dataclasses to resolve
    their own annotations.
    """
    path = ROOT / "lab" / "protocol-server" / "tn3270_server.py"
    spec = importlib.util.spec_from_file_location("tn3270_fixture", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


fixture_module = _load_fixture_module()


class FixtureServer:
    """A protocol fixture running in a background thread."""

    def __init__(self, scenario: Any, **kwargs: Any) -> None:
        self._scenario = scenario
        self._kwargs = kwargs
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self.server: Any = None
        self.port = 0

    def start(self) -> FixtureServer:
        def run() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            server = fixture_module.Tn3270Server(port=0, scenario=self._scenario, **self._kwargs)
            loop.run_until_complete(server.start())
            self.server = server
            self.port = server.port
            self._ready.set()
            loop.run_forever()

        self._thread = threading.Thread(target=run, daemon=True, name="fixture-server")
        self._thread.start()
        if not self._ready.wait(timeout=10):
            raise RuntimeError("the protocol fixture did not start")
        return self

    def stop(self) -> None:
        loop = self._loop
        if loop is None:
            return
        if self.server is not None:
            asyncio.run_coroutine_threadsafe(self.server.stop(), loop).result(timeout=5)
        loop.call_soon_threadsafe(loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5)


@pytest.fixture
def fixture_factory() -> Iterator[Any]:
    """Start protocol fixtures and stop them all at the end of a test."""
    started: list[FixtureServer] = []

    def make(scenario: Any = fixture_module.Scenario.NORMAL, **kwargs: Any) -> FixtureServer:
        server = FixtureServer(scenario, **kwargs).start()
        started.append(server)
        return server

    yield make
    for server in started:
        server.stop()


@pytest.fixture
def protocol_server(fixture_factory: Any) -> Any:
    return fixture_factory()


@pytest.fixture
def fixtures() -> Any:
    return fixture_module


@pytest.fixture
def closed_port() -> int:
    """A port nothing is listening on.

    Bound and released, so the number is real and free rather than a guess
    that might collide with something.
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# --------------------------------------------------------------------------
# A gateway wired to a protocol fixture, for API-level tests.
# --------------------------------------------------------------------------

DEV_SECRET = "test-only-secret-0123456789abcdef0123456789"

ALL_SCOPES = [
    "mainframe:session",
    "mainframe:action",
    "screen:read",
    "screen:write",
    "mainframe:submit",
    "mainframe:admin",
]


def write_policy(path: Path, port: int, **overrides: Any) -> Path:
    """A one-target policy document pointing at a fixture's actual port."""
    target: dict[str, Any] = {
        "targetId": "test-target",
        "host": "127.0.0.1",
        "port": port,
        "tls": "plaintext",
        "environment": "lab",
        "tenants": ["lab"],
        "principals": ["*"],
        "allowedHostnames": ["127.0.0.1", "localhost"],
        "allowedNetworks": ["127.0.0.0/8"],
        "deviceTypes": ["IBM-3278-2-E", "IBM-3278-2", "IBM-3278-3-E"],
        "allowedActions": ["*"],
        "maxSessions": 4,
        "requireExpectedScreenVersionFor": [],
        "requireApprovalFor": [],
    }
    target.update(overrides)
    path.write_text(json.dumps({"version": "test-v1", "targets": [target]}))
    return path


@pytest.fixture
def gateway_factory(tmp_path: Path) -> Iterator[Any]:
    """Build a TestClient over a gateway configured for a given fixture port."""
    from fastapi.testclient import TestClient

    from mainframe_gateway.api.app import create_app
    from mainframe_gateway.config.settings import Settings

    clients: list[Any] = []

    def make(port: int, **policy_overrides: Any) -> Any:
        policy = write_policy(tmp_path / f"policy-{port}.json", port, **policy_overrides)
        settings = Settings(
            environment="development",
            mode="standalone",
            dev_auth_enabled=True,
            dev_auth_secret=DEV_SECRET,
            policy_file=policy,
            allow_private_destinations=True,
            max_sessions_total=6,
            max_sessions_per_tenant=4,
            connect_timeout_ms=10_000,
            readiness_timeout_ms=10_000,
            audit_sink="none",
        )
        app = create_app(settings)
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def gateway(gateway_factory: Any, protocol_server: Any) -> Any:
    return gateway_factory(protocol_server.port)


def token_for(
    client: Any,
    *,
    tenant: str = "lab",
    scopes: list[str] | None = None,
    subject: str = "tester",
) -> str:
    response = client.post(
        "/dev/token",
        json={"subject": subject, "tenant": tenant, "scopes": scopes or ALL_SCOPES},
    )
    assert response.status_code == 200, response.text
    return str(response.json()["accessToken"])


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def create_session(client: Any, token: str, **body: Any) -> Any:
    payload: dict[str, Any] = {"targetId": "test-target"}
    payload.update(body)
    return client.post("/v1/mainframe/sessions", json=payload, headers=auth(token))


def do_action(
    client: Any, token: str, session_id: str, params: dict[str, Any], **extra: Any
) -> Any:
    body: dict[str, Any] = {"params": params}
    body.update(extra)
    return client.post(
        f"/v1/mainframe/sessions/{session_id}/actions", json=body, headers=auth(token)
    )
