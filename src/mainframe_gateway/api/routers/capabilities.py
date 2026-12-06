"""Capabilities, answered from the running configuration."""

from __future__ import annotations

from fastapi import APIRouter

from mainframe_gateway import __version__
from mainframe_gateway.api.dependencies import ComponentsDep, PrincipalDep
from mainframe_gateway.api.errors import ERROR_RESPONSES
from mainframe_gateway.models.actions import ActionType
from mainframe_gateway.models.capabilities import (
    CapabilitiesResponse,
    DeviceProfile,
    TargetSummary,
    TerminalLibraryInfo,
)
from mainframe_gateway.models.keys import TerminalKey
from mainframe_gateway.models.screens import Geometry
from mainframe_gateway.terminal.adapters.tnz_adapter import DEVICE_GEOMETRY

router = APIRouter(prefix="/v1/mainframe", tags=["capabilities"])


@router.get(
    "/capabilities",
    response_model=CapabilitiesResponse,
    response_model_exclude_none=True,
    responses=ERROR_RESPONSES,
    summary="What this deployment can do",
    description=(
        "Read from the running configuration and the installed terminal library, so a "
        "device "
        "type is advertised only if the adapter will request it. Whether a given host "
        "accepts "
        "one is reported per session, after negotiation. targets lists only "
        "destinations this "
        "caller is authorized for, without hostnames."
    ),
)
def capabilities(parts: ComponentsDep, principal: PrincipalDep) -> CapabilitiesResponse:
    import tnz

    settings = parts.settings
    profiles = [
        DeviceProfile(
            device_type=name,
            geometry=Geometry(rows=rows, columns=columns),
            extended=name.endswith("-E"),
            description=f"{rows}x{columns}"
            + (" with TN3270E extensions" if name.endswith("-E") else ""),
        )
        for name, (rows, columns) in sorted(DEVICE_GEOMETRY.items())
    ]
    targets = [
        TargetSummary(
            target_id=t.target_id,
            environment=t.environment.value,
            tls=t.tls.value,
            device_types=sorted(t.device_types),
            max_sessions=t.max_sessions,
            permitted_actions=sorted(t.allowed_actions),
        )
        for t in parts.targets.visible_to(principal)
    ]
    return CapabilitiesResponse(
        gateway_version=__version__,
        mode=settings.mode.value,
        api_versions=["v1"],
        actions=[a.value for a in ActionType],
        keys=[k.value for k in TerminalKey],
        device_profiles=profiles,
        code_pages=[
            "cp037",
            "cp273",
            "cp277",
            "cp278",
            "cp280",
            "cp284",
            "cp285",
            "cp297",
            "cp500",
            "cp871",
            "cp1047",
        ],
        terminal_library=TerminalLibraryInfo(
            name="tnz",
            version=getattr(tnz, "__version__", "unknown"),
            adapter=settings.terminal_adapter,
        ),
        targets=targets,
        raw_target_descriptor_enabled=settings.allow_raw_target_descriptor,
        mnemonic_parsing_enabled=settings.enable_mnemonic_parsing,
        limits={
            "maxSessionsTotal": settings.max_sessions_total,
            "maxSessionsPerTenant": settings.max_sessions_per_tenant,
            "maxQueuedActionsPerSession": settings.max_queued_actions_per_session,
            "maxActionTimeoutMs": settings.max_action_timeout_ms,
            "sessionAbsoluteLifetimeSeconds": settings.session_absolute_lifetime_seconds,
            "sessionIdleTimeoutSeconds": settings.session_idle_timeout_seconds,
        },
    )
