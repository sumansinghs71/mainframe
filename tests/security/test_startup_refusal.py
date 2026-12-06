"""The gateway refuses to start on a configuration that would serve insecurely.

`Settings.production_problems()` is unit tested, and `assert_usable()` raises
from it. What had never been checked is the thing an operator and an
orchestrator actually see: the **process**. A gateway that logs its objections
and then serves anyway is worse than one that will not start, and the
difference between those two is a `return` in `__main__`, not anything the
settings tests can see.

So these start a real process and read its exit status. 78 is `EX_CONFIG` from
sysexits, which is the conventional "your configuration is wrong" and is
distinguishable from a crash (non-zero, but not 78) and from a clean run (0).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

#: sysexits.h EX_CONFIG. The orchestrator's signal to stop restarting.
EX_CONFIG = 78

#: Enough configuration that only the production rules can object.
BASE = {
    "MFG_ENVIRONMENT": "production",
    "MFG_MODE": "standalone",
    "MFG_ROLE": "api+worker",
    "MFG_HOST": "127.0.0.1",
    # A real port, high and unlikely to be taken. The refusing tests never
    # get far enough to bind it; the one positive test does, and is stopped.
    "MFG_PORT": "18089",
}


def _run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "mainframe_gateway"],
        cwd=REPO,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO / "src"), **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_a_production_gateway_with_no_identity_does_not_start() -> None:
    result = _run(BASE)

    assert result.returncode == EX_CONFIG, (
        f"expected EX_CONFIG ({EX_CONFIG}); got {result.returncode}.\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    message = result.stderr

    # Every objection at once, so an operator fixes them in one pass rather
    # than discovering them one restart at a time.
    for expected in (
        "oidc_issuer",
        "oidc_jwks_url",
        "oidc_audience",
        "policy_file",
        "mode=standalone",
    ):
        assert expected in message, f"{expected!r} missing from:\n{message}"

    # Not in that list: oidc_required_scopes defaults to ("mainframe:session",),
    # so it is only a problem when somebody empties it. Its own test below.
    assert "oidc_required_scopes" not in message


def test_emptying_the_required_scopes_does_not_start() -> None:
    """A token that merely authenticates is not a token that authorises."""
    result = _run({**BASE, "MFG_OIDC_REQUIRED_SCOPES": "[]"})
    assert result.returncode == EX_CONFIG
    assert "oidc_required_scopes" in result.stderr


def test_development_tokens_in_production_do_not_start() -> None:
    result = _run({**BASE, "MFG_DEV_AUTH_ENABLED": "true"})
    assert result.returncode == EX_CONFIG
    assert "dev_auth_enabled" in result.stderr


def test_a_production_gateway_will_not_reach_private_destinations() -> None:
    result = _run({**BASE, "MFG_ALLOW_PRIVATE_DESTINATIONS": "true"})
    assert result.returncode == EX_CONFIG
    assert "allow_private_destinations" in result.stderr


def test_a_trust_store_that_is_not_there_stops_production_startup(tmp_path: Path) -> None:
    """A CA bundle the process cannot read is a configuration error, at startup.

    Not at the first session. Every session to a target that requires
    verification would be refused, and finding that out when a caller is
    mid-transaction against a production mainframe is too late.
    """
    result = _run({**BASE, "MFG_HOST_TLS_TRUST_STORE": str(tmp_path / "absent.pem")})
    assert result.returncode == EX_CONFIG
    assert "host_tls_trust_store" in result.stderr


def test_a_fully_configured_production_gateway_gets_past_its_own_checks(
    tmp_path: Path,
) -> None:
    """The negative tests are only meaningful if the positive one is reachable.

    Everything the production rules demand is supplied, and the process is
    expected to get *past* the configuration gate. It is stopped as soon as it
    does: what is being measured is that it no longer objects, not that it can
    serve, which the smoke walkthrough covers.
    """
    policy = tmp_path / "policy.json"
    policy.write_text(
        json.dumps(
            {
                "version": "prod-check-v1",
                "targets": [
                    {
                        "targetId": "mainframe",
                        "host": "mainframe.example.com",
                        "port": 992,
                        "tls": "required",
                        "environment": "production",
                        "tenants": ["payments"],
                        "principals": ["svc-*"],
                        "allowedHostnames": ["mainframe.example.com"],
                        "allowedNetworks": ["10.0.0.0/8"],
                        "deviceTypes": ["IBM-3278-2-E"],
                        "allowedActions": ["*"],
                        "maxSessions": 10,
                        "requireExpectedScreenVersionFor": ["pressKey:Enter"],
                        "requireApprovalFor": [],
                    }
                ],
            }
        )
    )

    environment = {
        **BASE,
        "MFG_MODE": "distributed",
        "MFG_DATABASE_URL": "postgresql://gateway@db/gateway",
        "MFG_OIDC_ISSUER": "https://issuer.example.com",
        "MFG_OIDC_JWKS_URL": "https://issuer.example.com/.well-known/jwks.json",
        "MFG_OIDC_AUDIENCE": "mainframe-gateway",
        "MFG_OIDC_REQUIRED_SCOPES": '["mainframe:session"]',
        "MFG_POLICY_FILE": str(policy),
        "MFG_DEV_AUTH_ENABLED": "false",
        "MFG_ALLOW_PRIVATE_DESTINATIONS": "false",
        "MFG_ALLOW_RAW_TARGET_DESCRIPTOR": "false",
        "MFG_AUDIT_SINK": "stdout",
    }

    process = subprocess.Popen(
        [sys.executable, "-m", "mainframe_gateway"],
        cwd=REPO,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO / "src"), **environment},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # If it is going to object, it objects immediately: the check runs
        # before uvicorn is imported, let alone a port bound.
        try:
            _stdout, stderr = process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            return  # still running, which is the pass

        raise AssertionError(
            f"the process exited with {process.returncode} on a configuration that "
            f"satisfies every production rule:\n{stderr}"
        )
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
