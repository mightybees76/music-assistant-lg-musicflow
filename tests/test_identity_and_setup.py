"""MAC normalization, identity, IPv4 setup validation and the setup flow."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from lg_musicflow.identity import normalize_mac, parse_identity
from lg_musicflow.validation import parse_hosts, parse_stream_port

PRODUCT_INFO = {
    "modelname": "NP8540",
    "petname": "Speaker A",
    "info": {"wirelessmac": "aa-bb-cc-00-00-01", "btmac": "aa:bb:cc:00:00:09", "bever": "1.2"},
}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("aa:bb:cc:00:00:01", "AA:BB:CC:00:00:01"),
        ("AA-BB-CC-00-00-01", "AA:BB:CC:00:00:01"),
        ("aabbcc000001", "AA:BB:CC:00:00:01"),
        ("00:00:00:00:00:00", None),
        ("ff:ff:ff:ff:ff:ff", None),
        ("aa:bb:cc", None),
        ("", None),
        (None, None),
        (42, None),
    ],
)
def test_normalize_mac(value: Any, expected: str | None) -> None:
    assert normalize_mac(value) == expected


def test_identity_from_product_info() -> None:
    identity = parse_identity("192.168.1.20", PRODUCT_INFO)
    assert identity is not None
    assert identity.mac == "AA:BB:CC:00:00:01"  # the Wi-Fi MAC, not the Bluetooth one
    assert identity.protocol_id == "lg_musicflow_aabbcc000001"
    assert identity.name == "Speaker A"
    assert identity.model == "NP8540"
    assert identity.software_version == "1.2"


def test_identity_falls_back_to_bluetooth_mac() -> None:
    identity = parse_identity("192.168.1.21", {"info": {"btmac": "aa:bb:cc:00:00:08"}})
    assert identity is not None
    assert identity.mac == "AA:BB:CC:00:00:08"
    assert identity.name == "LG Music Flow (192.168.1.21)"


def test_no_identity_without_mac() -> None:
    # never an IP-derived protocol id
    assert parse_identity("192.168.1.20", {"modelname": "NP8540", "info": {}}) is None


def test_parse_hosts_ipv4() -> None:
    result = parse_hosts("192.168.1.20, 192.168.1.21,192.168.1.20")
    assert result.hosts == ["192.168.1.20", "192.168.1.21"]
    assert result.invalid is None


@pytest.mark.parametrize(
    "bad", ["speaker.local", "fe80::1", "192.168.1.300", "0.0.0.0", "127.0.0.1"]
)
def test_parse_hosts_rejects(bad: str) -> None:
    result = parse_hosts(f"192.168.1.20,{bad}")
    assert result.invalid == bad
    assert result.hosts == ["192.168.1.20"]


def test_parse_hosts_empty_and_lists() -> None:
    assert parse_hosts("").hosts == []
    assert parse_hosts(None).hosts == []
    assert parse_hosts(["192.168.1.20", "192.168.1.21"]).hosts == ["192.168.1.20", "192.168.1.21"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (8193, 8193),
        ("8193", 8193),
        (1023, None),
        (65536, None),
        ("x", None),
        (None, None),
        (True, None),
    ],
)
def test_parse_stream_port(value: Any, expected: int | None) -> None:
    assert parse_stream_port(value) == expected


def test_public_defaults_are_empty() -> None:
    from lg_musicflow.constants import DEFAULT_HOSTS, DEFAULT_STREAM_PORT

    assert DEFAULT_HOSTS == ""
    assert DEFAULT_STREAM_PORT == 8193


def test_setup_validate() -> None:
    from lg_musicflow.setup_flow import validate

    values, errors = validate({"hosts": "192.168.1.20; 192.168.1.21", "stream_port": 8193})
    assert errors == {}
    assert values == {
        "hosts": "192.168.1.20,192.168.1.21",
        "stream_port": 8193,
        "pause_polling_when_idle": False,
        "equalise_group_volume": False,
    }

    _, errors = validate({"hosts": "speaker.local", "stream_port": 80})
    assert errors["hosts"].translation_key == "invalid_ipv4"
    assert errors["hosts"].translation_args == ["speaker.local"]
    assert errors["stream_port"].translation_key == "invalid_port"


def test_setup_entries_match_config_entry_fields() -> None:
    """The form is built with dataclasses.replace(entry, value=...), as the real flow does."""
    from dataclasses import replace

    from lg_musicflow.setup_flow import ENTRIES

    keys = [entry.key for entry in ENTRIES]
    assert keys == ["hosts", "stream_port", "pause_polling_when_idle", "equalise_group_volume"]
    assert ENTRIES[2].default_value is False  # off by default: H5/H7 speakers do not need it
    assert ENTRIES[3].default_value is False  # off by default: balance may be deliberate
    prefilled = [replace(entry, value="x") for entry in ENTRIES]
    assert all(entry.value == "x" for entry in prefilled)
    assert ENTRIES[0].default_value == ""


def test_setup_keeps_the_idle_option() -> None:
    from lg_musicflow.setup_flow import validate

    values, errors = validate(
        {"hosts": "192.168.1.20", "stream_port": 8193, "pause_polling_when_idle": True}
    )
    assert errors == {}
    assert values["pause_polling_when_idle"] is True
    assert values["equalise_group_volume"] is False
    values, _ = validate(
        {"hosts": "192.168.1.20", "stream_port": 8193, "equalise_group_volume": True}
    )
    assert values["equalise_group_volume"] is True


def test_run_setup_loops_until_valid() -> None:
    from lg_musicflow.setup_flow import run_setup

    class Session:
        def __init__(self) -> None:
            self.context = SimpleNamespace(setup_data={})
            self.forms: list[dict[str, Any]] = []
            self.finished: dict[str, Any] | None = None
            self.answers = [
                {"hosts": "speaker.local", "stream_port": 8193},
                {"hosts": "192.168.1.20,192.168.1.21", "stream_port": 8193},
            ]

        async def form(self, entries: list[Any], **kwargs: Any) -> dict[str, Any]:
            self.forms.append({"entries": entries, **kwargs})
            return self.answers.pop(0)

        async def finish(self, values: dict[str, Any]) -> dict[str, str]:
            self.finished = values
            return {"instance_id": "lg_musicflow"}

    session = Session()
    asyncio.run(run_setup(session))  # type: ignore[arg-type]
    assert len(session.forms) == 2
    assert session.forms[0]["errors"] is None
    assert "hosts" in session.forms[1]["errors"]
    # the rejected value is shown again for correction
    assert session.forms[1]["entries"][0].value == "speaker.local"
    assert session.finished == {
        "hosts": "192.168.1.20,192.168.1.21",
        "stream_port": 8193,
        "pause_polling_when_idle": False,
        "equalise_group_volume": False,
    }
