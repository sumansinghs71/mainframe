"""What this deployment can actually do.

``GET /v1/mainframe/capabilities`` answers from the running configuration and
the installed terminal library, never from a hand-maintained list. A device
type appears here only if the adapter in use claims support for it, so the
document cannot advertise a geometry the library would reject.
"""

from __future__ import annotations

from mainframe_gateway.models.base import ApiModel
from mainframe_gateway.models.screens import Geometry


class DeviceProfile(ApiModel):
    """A supported device type and the geometry it implies."""

    device_type: str
    geometry: Geometry
    extended: bool
    description: str


class TargetSummary(ApiModel):
    """A destination this caller is allowed to see.

    Hostnames are deliberately omitted: a caller does not need one, and a
    destination list is a map of somebody's internal network.
    """

    target_id: str
    environment: str
    tls: str
    device_types: list[str]
    max_sessions: int
    permitted_actions: list[str]


class TerminalLibraryInfo(ApiModel):
    name: str
    version: str
    adapter: str


class CapabilitiesResponse(ApiModel):
    gateway_version: str
    mode: str
    api_versions: list[str]
    actions: list[str]
    keys: list[str]
    device_profiles: list[DeviceProfile]
    code_pages: list[str]
    terminal_library: TerminalLibraryInfo
    targets: list[TargetSummary]
    raw_target_descriptor_enabled: bool
    mnemonic_parsing_enabled: bool
    limits: dict[str, int]


class HealthResponse(ApiModel):
    """Liveness and readiness.

    Liveness never depends on a mainframe being reachable: a host outage is
    not a reason to have the orchestrator restart the gateway. Readiness
    reflects this process's configured role and its own dependencies.
    """

    status: str
    mode: str
    role: str
    checks: dict[str, str]
    version: str
