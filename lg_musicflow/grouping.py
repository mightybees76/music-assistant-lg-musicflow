"""Native LG Music Flow grouping: the GROUP_SET definition and the reported topology."""

# Derived from a capture of the official LG Music Flow app and verified on two H5 units:
# the app sends GROUP_SET {"grinfo": <XML>, "isAllWired": false} to the slave(s) first and
# then to the master, and GROUP_DESTROY to every speaker to dissolve a group. PRODUCT_INFO
# reports the result as info.groupid and info.spktype.

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import escape

SPK_ALONE = 0
SPK_MASTER = 1
SPK_SLAVE = 2
# grcol in the definition; the app's pairing used 1 (the speakers' LEDs turn green)
GROUP_COLOR = 1


@dataclass(slots=True, frozen=True)
class GroupSlave:
    """A slave in a group definition."""

    ip_address: str
    model: str


@dataclass(slots=True, frozen=True)
class Topology:
    """The group a speaker reports it belongs to."""

    group_id: int = 0
    speaker_type: int = SPK_ALONE

    @property
    def grouped(self) -> bool:
        """Return whether the speaker is in a group."""
        return self.group_id != 0 and self.speaker_type in (SPK_MASTER, SPK_SLAVE)

    @property
    def master(self) -> bool:
        """Return whether the speaker leads a group."""
        return self.grouped and self.speaker_type == SPK_MASTER

    @property
    def slave(self) -> bool:
        """Return whether the speaker follows a group leader."""
        return self.grouped and self.speaker_type == SPK_SLAVE


def group_id_for(master_ip: str) -> int:
    """Return the group id the app uses: the last number of the master's IPv4 address."""
    return int(master_ip.rsplit(".", 1)[-1])


def build_grinfo(
    master_ip: str,
    master_name: str,
    master_bt_mac: str,
    slaves: list[GroupSlave],
    *,
    color: int = GROUP_COLOR,
) -> str:
    """
    Build the GROUP_SET group definition.

    For one slave this is byte for byte what the official app sent. With several slaves the
    slave list is numbered the same way; that form has not been seen in a capture.
    Text values are XML-escaped (a speaker name can contain "&" or "<").
    """
    if not slaves:
        raise ValueError("A group needs at least one slave")
    items = "".join(
        f'<item id="{index}"><ipAddr>{escape(slave.ip_address)}</ipAddr>'
        f"<model>{escape(slave.model)}</model></item>"
        for index, slave in enumerate(slaves, start=1)
    )
    return (
        f'<envelope><grnum>1</grnum><gr id="1"><groupid>{group_id_for(master_ip)}</groupid>'
        f"<grcol>{color}</grcol><master><ipAddr>{escape(master_ip)}</ipAddr>"
        f"<name>{escape(master_name)}</name>"
        f"<device_id>MUSICFLOW/{escape(master_bt_mac)}</device_id></master>"
        f"<slave><num>{len(slaves)}</num>{items}</slave>"
        "<del><num>0</num></del></gr></envelope>"
    )


def _int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def parse_topology(product_info: dict[str, Any]) -> Topology:
    """Read info.groupid and info.spktype from a PRODUCT_INFO response."""
    info = product_info.get("info")
    details = info if isinstance(info, dict) else {}
    return Topology(
        group_id=_int(details.get("groupid")),
        speaker_type=_int(details.get("spktype")),
    )
