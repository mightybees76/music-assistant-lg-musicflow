"""Stable speaker identity read from PRODUCT_INFO."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

PROTOCOL_ID_PREFIX = "lg_musicflow_"
_INVALID_MACS = {"000000000000", "FFFFFFFFFFFF"}


def normalize_mac(value: object) -> str | None:
    """
    Return a MAC address as upper-case colon-separated octets, or None when invalid.

    Music Assistant stores MAC identifiers in this form (DeviceInfo.add_identifier), so
    the native protocol and the DLNA renderer of the same speaker compare equal.
    """
    if not isinstance(value, str) or not value:
        return None
    compact = re.sub(r"[^0-9A-Fa-f]", "", value).upper()
    if len(compact) != 12 or compact in _INVALID_MACS:
        return None
    return ":".join(compact[index : index + 2] for index in range(0, 12, 2))


def _details(product_info: dict[str, Any]) -> dict[str, Any]:
    nested = product_info.get("info")
    return nested if isinstance(nested, dict) else {}


def _text(*values: object) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


@dataclass(slots=True, frozen=True)
class SpeakerIdentity:
    """What identifies one speaker, read once during discovery."""

    host: str
    mac: str
    name: str
    model: str
    software_version: str | None = None
    uuid: str | None = None
    # the Bluetooth MAC: a group definition names its master by it
    bt_mac: str | None = None

    @property
    def protocol_id(self) -> str:
        """Return the protocol id, stable across IP address changes."""
        return PROTOCOL_ID_PREFIX + self.mac.replace(":", "").lower()


def parse_identity(host: str, product_info: dict[str, Any]) -> SpeakerIdentity | None:
    """
    Build a speaker identity from a PRODUCT_INFO response.

    Field locations follow the working Home Assistant integration: the MAC is
    info.wirelessmac (falling back to info.btmac), the name info.name or petname and the
    model modelname. Returns None when no valid MAC address is present: a protocol is
    never registered under an IP-derived id.
    """
    details = _details(product_info)
    mac = normalize_mac(
        details.get("wirelessmac")
        or product_info.get("wirelessmac")
        or details.get("btmac")
        or product_info.get("btmac")
    )
    if mac is None:
        return None
    name = _text(details.get("name"), product_info.get("petname"), details.get("petname"))
    model = _text(product_info.get("modelname"), details.get("modelname")) or "Music Flow"
    return SpeakerIdentity(
        host=host,
        mac=mac,
        name=name or f"LG {model} ({host})",
        model=model,
        software_version=_text(details.get("bever")),
        uuid=_text(details.get("uuid"), product_info.get("uuid")),
        bt_mac=normalize_mac(details.get("btmac") or product_info.get("btmac")),
    )
