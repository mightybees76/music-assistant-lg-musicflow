"""Fakes for the Music Assistant server objects the provider talks to."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

ENCRYPTED_PREFIX = "encrypted:"


def encrypt(value: str) -> str:
    """Mimic Music Assistant encrypting string setup values at rest."""
    return ENCRYPTED_PREFIX + value[::-1]


class FakeProtocolConfig:
    """Stands in for the base protocol config (no stored values)."""

    enabled = True
    setup_data: dict[str, Any] = {}
    default_name = None

    def get_value(self, key: str, default: Any = None) -> Any:
        return default


class FakeConfig:
    def __init__(self, provider_setup_data: dict[str, Any] | None = None) -> None:
        self.provider_setup_data = provider_setup_data or {}

    def get(self, key: str, default: Any = None) -> Any:
        if key.endswith("/setup_data"):
            return self.provider_setup_data
        return default

    def decrypt_string(self, value: str) -> str:
        if value.startswith(ENCRYPTED_PREFIX):
            return value[len(ENCRYPTED_PREFIX) :][::-1]
        return value

    def get_base_protocol_config(self, protocol_id: str, provider_id: str) -> FakeProtocolConfig:
        return FakeProtocolConfig()

    def get_protocol_value(self, protocol_id: str, key: str, default: Any = None) -> Any:
        return default

    def get_raw_provider_config_value(self, *args: Any, **kwargs: Any) -> Any:
        return None


class FakePlayer:
    """The player a protocol is attached to."""

    def __init__(self, protocol: Any) -> None:
        self.player_id = "pl" + protocol.protocol_id[-6:]
        self.name = "Speaker A in MA"
        self.attached_protocols = {protocol.protocol_id: protocol}

    def update_state(self, force_update: bool = False, signal_event: bool = True) -> None:
        return


class FakePlayers:
    def __init__(self) -> None:
        self.registered: dict[str, Any] = {}
        self.register_calls: list[str] = []
        self.unattached_updates = 0
        # False mimics Music Assistant keeping a protocol unattached (disabled player)
        self.attach = True

    async def register(self, protocol: Any) -> None:
        self.register_calls.append(protocol.protocol_id)
        if self.attach:
            self.registered[protocol.protocol_id] = protocol
            protocol.set_player(FakePlayer(protocol))

    async def unregister(self, protocol_id: str) -> None:
        if (protocol := self.registered.pop(protocol_id, None)) is not None:
            protocol.set_player(None)

    def get_protocol(self, protocol_id: str) -> Any:
        return self.registered.get(protocol_id)

    def iter_protocols(self, provider_id: str) -> list[Any]:
        return list(self.registered.values())

    def on_unattached_protocol_update(self, protocol: Any) -> None:
        self.unattached_updates += 1


class FakeStreams:
    def __init__(self) -> None:
        self.url = "http://192.168.1.10:8097/flow/s1/q1/i1/lg_musicflow_aabbcc000001.mp3"

    async def resolve_stream_url(self, player_id: str, media: Any, queue_index: Any = None) -> str:
        return self.url


@dataclass
class FakeProviderConfig:
    instance_id: str = "lg_musicflow"
    name: str | None = None
    setup_data: dict[str, Any] = field(default_factory=dict)
    values: dict[str, Any] = field(default_factory=dict)

    def get_value(self, key: str, default: Any = None) -> Any:
        return default


class FakeMass:
    def __init__(self, provider_setup_data: dict[str, Any] | None = None) -> None:
        self.config = FakeConfig(provider_setup_data)
        self.players = FakePlayers()
        self.streams = FakeStreams()
        self.cache = SimpleNamespace()
        self.http_session = None
        self.closing = False


def make_provider(provider_setup_data: dict[str, Any] | None = None) -> Any:
    """Construct the real provider class against a fake server."""
    from lg_musicflow.provider import LGMusicFlowProvider

    mass = FakeMass(provider_setup_data)
    manifest = SimpleNamespace(domain="lg_musicflow", type="player")
    config = FakeProviderConfig(setup_data=dict(provider_setup_data or {}))
    return LGMusicFlowProvider(mass, manifest, config)  # type: ignore[arg-type]


class SpeakerNetwork:
    """
    The speakers' side of native grouping, as observed with the LG app and on hardware:
    GROUP_SET makes the master (named in the definition) report spktype 1 and every other
    receiver spktype 2, both with the group id; GROUP_DESTROY makes a speaker alone again.
    """

    def __init__(self) -> None:
        self.topology: dict[str, tuple[int, int]] = {}
        self.commands: list[tuple[str, str]] = []
        self.grinfo: list[str] = []

    def group_set(self, host: str, grinfo: str) -> None:
        import re

        self.commands.append(("GROUP_SET", host))
        self.grinfo.append(grinfo)
        group_match = re.search(r"<groupid>(\d+)</groupid>", grinfo)
        master_match = re.search(r"<master><ipAddr>([^<]+)</ipAddr>", grinfo)
        assert group_match is not None and master_match is not None
        group_id = int(group_match.group(1))
        master = master_match.group(1)
        self.topology[host] = (group_id, 1 if host == master else 2)

    def group_destroy(self, host: str) -> None:
        self.commands.append(("GROUP_DESTROY", host))
        self.topology[host] = (0, 0)

    def product_info(self, host: str, info: dict[str, Any]) -> dict[str, Any]:
        group_id, speaker_type = self.topology.get(host, (0, 0))
        details = dict(info.get("info", {}))
        details.update(groupid=group_id, spktype=speaker_type)
        return {**info, "info": details}


class RecordingClient:
    """A speaker client fake that records commands and can be slowed down."""

    def __init__(self, host: str = "192.168.1.20", delay: float = 0.0) -> None:
        self.host = host
        self.delay = delay
        self.events: list[tuple[str, str]] = []
        self.state: dict[str, Any] = {
            "play": {"playing": 3, "position": 0},
            "func": {"mute": False},
            "settings": {"vol": 40},
        }
        self.play_result: Any = None
        self.play_error: Exception | None = None
        self.closed = False
        self.network: SpeakerNetwork | None = None
        self.info: dict[str, Any] = {"modelname": "NP8540", "info": {}}

    async def async_get_product_info(self) -> dict[str, Any]:
        await self._step("product_info")
        if self.network is not None:
            return self.network.product_info(self.host, self.info)
        return self.info

    async def async_group_set(self, grinfo: str) -> None:
        await self._step("group_set")
        if self.network is not None:
            self.network.group_set(self.host, grinfo)

    async def async_group_destroy(self) -> None:
        await self._step("group_destroy")
        if self.network is not None:
            self.network.group_destroy(self.host)

    async def _step(self, name: str) -> None:
        self.events.append(("start", name))
        await asyncio.sleep(self.delay)
        self.events.append(("end", name))

    async def async_get_state(self) -> dict[str, Any]:
        await self._step("state")
        return self.state

    async def async_play_media(self, url: str, **kwargs: Any) -> Any:
        from lg_musicflow.client import LocalPlayResult

        self.events.append(("start", "play"))
        # the seven-step transaction: yield between each command like the real client
        for _ in range(7):
            await asyncio.sleep(self.delay)
        self.events.append(("end", "play"))
        if self.play_error is not None:
            raise self.play_error
        return self.play_result or LocalPlayResult(
            acknowledged=True, retained=True, playback_state=4, uri=url
        )

    async def async_media_play(self) -> None:
        await self._step("resume")

    async def async_media_pause(self) -> None:
        await self._step("pause")

    async def async_media_stop(self) -> None:
        await self._step("stop")

    async def async_set_volume(self, volume: int) -> None:
        self.state["settings"]["vol"] = volume
        await self._step("volume")

    async def async_set_mute(self, mute: bool) -> None:
        await self._step("mute")

    async def async_close(self) -> None:
        self.closed = True


class FakeStreamManager:
    def __init__(self) -> None:
        self.prepared: list[str] = []
        self.released: list[str | None] = []
        self._next = 1

    async def async_prepare(self, url: str, **kwargs: Any) -> Any:
        from lg_musicflow.stream import classify_stream_url

        kind = classify_stream_url(url, kwargs.get("duration", 0))
        object_id = str(self._next)
        self._next += 1
        self.prepared.append(object_id)
        return SimpleNamespace(
            object_id=object_id, url=f"http://192.168.1.10:8193/audio-item-x-{object_id}", kind=kind
        )

    async def async_release(self, object_id: str | None) -> None:
        self.released.append(object_id)
