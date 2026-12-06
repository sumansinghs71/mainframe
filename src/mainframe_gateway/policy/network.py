"""Destination resolution, and the address checks that make it safe.

The threat this module exists for: a caller who can influence a destination
can make the gateway open a TCP connection from inside the network the gateway
sits in. On a cloud instance the first thing worth reaching is the metadata
endpoint; on a corporate network it is everything.

Two rules do the work.

**Resolve once, connect to what was checked.** The policy decision and the
socket must use the same address. Checking a hostname and then handing the
name to ``connect()`` lets DNS answer differently the second time -- the
rebinding attack -- so resolution happens here, every returned address is
checked, and :class:`~mainframe_gateway.terminal.adapters.base.ConnectionSpec`
carries the literal address the socket will use.

**Deny by default.** Private, loopback and link-local ranges are blocked
unless a deployment explicitly turns them on, which only the local lab does.
The metadata ranges are blocked in every mode, with no setting to turn them
back on.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass

from mainframe_gateway.config.settings import Settings
from mainframe_gateway.models.errors import AuthorizationError, ErrorCode

#: Blocked in every mode, including the lab. These are not destinations a
#: terminal gateway has any reason to reach, and reaching them is the payload
#: of most server-side request forgery.
ALWAYS_BLOCKED: tuple[str, ...] = (
    "169.254.0.0/16",  # link-local: AWS/GCP/Azure instance metadata
    "fe80::/10",
    "fd00:ec2::254/128",  # AWS IMDS over IPv6
    "100.100.100.200/32",  # Alibaba metadata
    "192.0.0.0/24",  # IETF protocol assignments
    "0.0.0.0/8",  # "this network"
    "255.255.255.255/32",
    "224.0.0.0/4",  # multicast
    "ff00::/8",
)


@dataclass(frozen=True, slots=True)
class ResolvedDestination:
    """A destination that has been resolved and checked."""

    host: str
    address: str
    port: int
    family: int

    @property
    def is_ipv6(self) -> bool:
        return self.family == socket.AF_INET6


class NetworkGuard:
    """Resolves destinations and refuses the ones policy does not allow."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._always_blocked = tuple(
            ipaddress.ip_network(cidr) for cidr in ALWAYS_BLOCKED
        )
        self._configured_blocked = tuple(
            ipaddress.ip_network(cidr) for cidr in settings.blocked_cidrs
        )

    def check_address(self, address: str) -> None:
        """Raise unless this IP literal may be connected to."""
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise AuthorizationError(
                ErrorCode.TARGET_ADDRESS_BLOCKED, f"{address!r} is not an IP address"
            ) from exc

        for network in self._always_blocked:
            if ip.version == network.version and ip in network:
                raise AuthorizationError(
                    ErrorCode.TARGET_ADDRESS_BLOCKED,
                    f"destination {address} is in {network}, which is blocked in every mode",
                )
        for network in self._configured_blocked:
            if ip.version == network.version and ip in network:
                raise AuthorizationError(
                    ErrorCode.TARGET_ADDRESS_BLOCKED,
                    f"destination {address} is in the blocked range {network}",
                )

        if self._settings.allow_private_destinations:
            return

        if ip.is_loopback:
            raise AuthorizationError(
                ErrorCode.TARGET_ADDRESS_BLOCKED,
                f"destination {address} is loopback; enable allow_private_destinations "
                "only for a local lab",
            )
        if ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_unspecified:
            raise AuthorizationError(
                ErrorCode.TARGET_ADDRESS_BLOCKED,
                f"destination {address} is in a private or reserved range",
            )

    def resolve(self, host: str, port: int) -> ResolvedDestination:
        """Resolve ``host`` and return one checked address.

        **Every** address the resolver returns is checked, not just the one
        that gets used: a name that resolves to both a public address and
        127.0.0.1 is a rebinding attempt, and accepting it because the first
        answer looked fine would be the hole.
        """
        try:
            infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        except socket.gaierror as exc:
            raise AuthorizationError(
                ErrorCode.TARGET_RESOLUTION_FAILED,
                f"cannot resolve destination host {host!r}",
            ) from exc

        if not infos:
            raise AuthorizationError(
                ErrorCode.TARGET_RESOLUTION_FAILED, f"no addresses for {host!r}"
            )

        candidates: list[ResolvedDestination] = []
        for family, _type, _proto, _canon, sockaddr in infos:
            address = str(sockaddr[0])
            self.check_address(address)
            candidates.append(
                ResolvedDestination(host=host, address=address, port=port, family=family)
            )

        return candidates[0]
