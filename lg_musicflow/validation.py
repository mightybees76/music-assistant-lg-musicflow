"""Validation of the setup values (no Music Assistant imports)."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass

MIN_STREAM_PORT = 1024
MAX_STREAM_PORT = 65535
_SEPARATORS = re.compile(r"[\s,;]+")


@dataclass(slots=True, frozen=True)
class HostsResult:
    """Parsed speaker addresses, or the first entry that is not a valid IPv4 address."""

    hosts: list[str]
    invalid: str | None = None


def parse_hosts(value: object) -> HostsResult:
    """
    Parse the configured speaker addresses.

    Accepts a comma, semicolon or whitespace separated string (or a list of strings).
    Only IPv4 addresses are accepted: the stream server authorizes requests by the
    speaker's IPv4 address. Duplicates are dropped, order is kept.
    """
    if value is None:
        items: list[str] = []
    elif isinstance(value, str):
        items = [item for item in _SEPARATORS.split(value) if item]
    elif isinstance(value, (list, tuple)):
        items = [part for item in value for part in _SEPARATORS.split(str(item)) if part]
    else:
        items = [str(value)]
    hosts: list[str] = []
    for item in items:
        try:
            address = ipaddress.IPv4Address(item)
        except ValueError:
            return HostsResult(hosts=hosts, invalid=item)
        if address.is_unspecified or address.is_multicast or address.is_loopback:
            return HostsResult(hosts=hosts, invalid=item)
        text = str(address)
        if text not in hosts:
            hosts.append(text)
    return HostsResult(hosts=hosts)


def parse_stream_port(value: object) -> int | None:
    """Return the stream server port, or None when it is not a valid unprivileged port."""
    if isinstance(value, bool):
        return None
    try:
        if isinstance(value, str):
            port = int(value.strip())
        elif isinstance(value, int | float):
            port = int(value)
        else:
            return None
    except (TypeError, ValueError):
        return None
    if not MIN_STREAM_PORT <= port <= MAX_STREAM_PORT:
        return None
    return port
