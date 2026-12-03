"""IP address, network, and glob parsing on the stdlib ipaddress module.

Replaces netaddr (IPAddress/IPNetwork/IPGlob/IPSet). Behavior is matched to
netaddr 1.3.0 as empirically probed: globs accept ranges and wildcards in the
fourth octet only ("192.168.65.100-120", "10.0.0.*" — at most 256 addresses),
networks are lenient about host bits ("10.0.0.5/24"), and everything else
raises ValueError (netaddr raised AddrFormatError, which callers caught).
"""

import ipaddress
from collections.abc import Iterator
from typing import Any

__all__ = ["parse_address", "parse_network", "glob_addresses", "glob_contains"]


def parse_address(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Return an IPv4/IPv6 address; ValueError for anything unparseable."""
    return ipaddress.ip_address(value)


def parse_network(value: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    """Return a network, lenient about host bits (netaddr.IPNetwork parity)."""
    return ipaddress.ip_network(value, strict=False)


def glob_addresses(value: str) -> Iterator[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Yield addresses covered by a fourth-octet glob, ascending.

    Accepted forms (netaddr IPGlob parity): "A.B.C.D", "A.B.C.D-E",
    "A.B.C.*". Anything else — multi-octet ranges, comma lists, CIDR —
    raises ValueError so callers can fall through to the next tier.
    """
    parts = str(value).split(".")
    if len(parts) != 4:
        raise ValueError(f"not an IP glob: {value}")
    head = []
    for part in parts[:3]:
        if not part.isdigit():
            raise ValueError(f"not an IP glob: {value}")
        octet = int(part)
        if octet > 255:
            raise ValueError(f"not an IP glob: {value}")
        head.append(str(octet))
    last = parts[3]
    if last == "*":
        low, high = 0, 255
    elif "-" in last:
        start, _, end = last.partition("-")
        if not (start.isdigit() and end.isdigit()):
            raise ValueError(f"not an IP glob: {value}")
        low, high = int(start), int(end)
        if low > high or high > 255:
            raise ValueError(f"not an IP glob: {value}")
    elif last.isdigit() and int(last) <= 255:
        low = high = int(last)
    else:
        raise ValueError(f"not an IP glob: {value}")
    prefix = ".".join(head)
    for octet in range(low, high + 1):
        yield ipaddress.ip_address(f"{prefix}.{octet}")


def glob_contains(value: str, address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True if address falls inside the fourth-octet glob (at most 256 checks)."""
    return any(candidate == address for candidate in glob_addresses(value))


def peer_address(t: Any) -> tuple[Any, Any]:
    """(host, port) of the connection's far end.

    A tunneled Transport wraps a Channel whose getpeername() reports the
    jump host's socket - the wrong answer for %ip%, *enable, *info, the
    CheckHostIP pass, and authfile filter matching. connection_worker
    stamps the configured target on such transports as radssh_peer; direct
    sockets fall back to getpeername(). This is the only way to name a
    connection's far end.
    """
    peer = getattr(t, "radssh_peer", None)
    resolved: tuple[Any, Any] = peer if peer is not None else t.getpeername()
    return resolved
