"""
Minimal stand-ins for the Music Assistant APIs this provider uses.

Installed by conftest.py only when the real `music_assistant` package is not
importable, so the provider's own logic can be tested anywhere. The names, signatures
and behaviour mirror Music Assistant 2.11.0.dev2026120303 (the DEV server this provider
targets). With the real server installed, the tests run against the real classes.
"""

from __future__ import annotations

import logging
import sys
import types
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ContentType(StrEnum):
    MP3 = "mp3"
    FLAC = "flac"
    WAV = "wav"


class IdentifierType(StrEnum):
    MAC_ADDRESS = "mac_address"
    SERIAL_NUMBER = "serial_number"
    UUID = "uuid"
    IP_ADDRESS = "ip_address"
    UNKNOWN = "unknown"


class PlaybackState(StrEnum):
    IDLE = "idle"
    PAUSED = "paused"
    PLAYING = "playing"
    UNKNOWN = "unknown"


class PlayerFeature(StrEnum):
    POWER = "power"
    VOLUME_SET = "volume_set"
    VOLUME_MUTE = "volume_mute"
    PAUSE = "pause"
    ENQUEUE = "enqueue"
    PLAY_MEDIA = "play_media"
    SET_MEMBERS = "set_members"


class PlayerType(StrEnum):
    PLAYER = "player"
    GROUP = "group"


class ProtocolRole(StrEnum):
    NATIVE = "native"
    AUDIO = "audio"


class ConfigEntryType(StrEnum):
    BOOLEAN = "boolean"
    STRING = "string"
    INTEGER = "integer"


class ProviderFeature(StrEnum):
    REMOVE_PLAYER = "remove_player"


class MediaType(StrEnum):
    TRACK = "track"
    UNKNOWN = "unknown"


class MusicAssistantError(Exception):
    def __init__(self, *args: object, **kwargs: Any) -> None:
        super().__init__(*args)


class PlayerCommandFailed(MusicAssistantError):
    pass


class UnplayableMediaError(MusicAssistantError):
    pass


class PlayerUnavailableError(MusicAssistantError):
    pass


@dataclass
class DeviceInfo:
    model: str = "Unknown model"
    manufacturer: str = "Unknown Manufacturer"
    software_version: str | None = None
    model_id: str | None = None
    manufacturer_id: str | None = None
    identifiers: dict[IdentifierType, str] = field(default_factory=dict)

    @property
    def ip_address(self) -> str | None:
        return self.identifiers.get(IdentifierType.IP_ADDRESS)

    @ip_address.setter
    def ip_address(self, value: str | None) -> None:
        if not value:
            self.identifiers.pop(IdentifierType.IP_ADDRESS, None)
        else:
            self.identifiers[IdentifierType.IP_ADDRESS] = value

    def add_identifier(self, identifier_type: IdentifierType, value: str | None) -> None:
        if not value:
            self.identifiers.pop(identifier_type, None)
            return
        if identifier_type == IdentifierType.MAC_ADDRESS:
            value = value.upper().replace("-", ":")
        self.identifiers[identifier_type] = value


@dataclass(kw_only=True)
class PlayerMedia:
    uri: str
    media_type: MediaType = MediaType.UNKNOWN
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration: float | None = None
    source_id: str | None = None
    queue_item_id: str | None = None


@dataclass(kw_only=True)
class ConfigEntry:
    key: str
    type: ConfigEntryType
    default_value: Any = None
    required: bool = True
    range: tuple[int, int] | None = None
    description: str | None = None
    label: str | None = None
    value: Any = None


class PlaybackMethod(StrEnum):
    TRACK_BY_TRACK = "track_by_track"
    PLAYER_QUEUE = "player_queue"
    CONTINUOUS = "continuous"


class PlaybackQuality(StrEnum):
    LOSSLESS_UNCOMPRESSED = "lossless_uncompressed"
    LOSSLESS_COMPRESSED = "lossless_compressed"
    COMPRESSED = "compressed"


class SetupFlowError(Exception):
    def __init__(
        self,
        message: str,
        translation_key: str | None = None,
        translation_args: list[Any] | None = None,
        translation_owner: str | None = None,
    ) -> None:
        super().__init__(message)
        self.translation_key = translation_key
        self.translation_args = translation_args or []
        self.translation_owner = translation_owner


_LOGGER = logging.getLogger("music_assistant")


class PlayerProtocol:
    """Mirrors the parts of music_assistant.models.player_protocol.PlayerProtocol used."""

    _attr_role = ProtocolRole.NATIVE
    _attr_type = PlayerType.PLAYER
    _attr_available = True
    _attr_name: str | None = None
    _attr_playback_state = PlaybackState.IDLE
    _attr_volume_level: int | None = None
    _attr_volume_muted: bool | None = None
    _attr_elapsed_time: float | None = None
    _attr_elapsed_time_last_updated: float | None = None
    _attr_current_media: PlayerMedia | None = None
    _attr_needs_poll = False
    _attr_poll_interval = 30
    _attr_stops_on_pause = False

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "requires_flow_mode" in cls.__dict__:
            _LOGGER.warning(
                "%s.%s overrides requires_flow_mode, which is deprecated and stops being read "
                "in a later release: declare playback_methods instead",
                cls.__module__,
                cls.__qualname__,
            )

    def __init__(self, provider: Any, protocol_id: str) -> None:
        self.mass = provider.mass
        self.logger = provider.logger
        self._attr_supported_features: set[PlayerFeature] = set()
        self._attr_device_info = DeviceInfo()
        self._protocol_id = protocol_id
        self._provider = provider
        self._player: Any = None
        self._config = self.mass.config.get_base_protocol_config(protocol_id, provider.instance_id)
        self._on_detach_callbacks: list[Any] = []

    @property
    def protocol_id(self) -> str:
        return self._protocol_id

    @property
    def provider_id(self) -> str:
        return self._provider.instance_id

    @property
    def type(self) -> PlayerType:
        return self._attr_type

    @property
    def group_members(self) -> list[str]:
        return []

    @property
    def can_group_with(self) -> set[str]:
        return set()

    @property
    def prefer_native_grouping(self) -> bool:
        return False

    @property
    def synced_to(self) -> str | None:
        # the default implementation of the real base class
        if self.type == PlayerType.GROUP:
            return None
        for protocol in self.mass.players.iter_protocols(self.provider_id):
            if protocol.type == PlayerType.GROUP or not protocol.available:
                continue
            if self.protocol_id in protocol.group_members and protocol is not self:
                return protocol.protocol_id
        return None

    async def ungroup(self) -> None:
        # the default implementation of the real base class
        if self.synced_to:
            if leader := self._provider.get_protocol(self.synced_to):
                await leader.set_members(player_ids_to_remove=[self.protocol_id])
        elif self.group_members:
            await self.set_members(player_ids_to_remove=self.group_members)

    @property
    def provider(self) -> Any:
        return self._provider

    @property
    def player(self) -> Any:
        return self._player

    @property
    def name(self) -> str | None:
        return self._attr_name

    @property
    def available(self) -> bool:
        return self._attr_available

    @property
    def role(self) -> ProtocolRole:
        return self._attr_role

    @property
    def supported_features(self) -> set[PlayerFeature]:
        return self._attr_supported_features

    @property
    def playback_state(self) -> PlaybackState:
        return self._attr_playback_state

    @property
    def volume_level(self) -> int | None:
        return self._attr_volume_level

    @property
    def volume_muted(self) -> bool | None:
        return self._attr_volume_muted

    @property
    def elapsed_time(self) -> float | None:
        return self._attr_elapsed_time

    @property
    def elapsed_time_last_updated(self) -> float | None:
        return self._attr_elapsed_time_last_updated

    @property
    def current_media(self) -> PlayerMedia | None:
        return self._attr_current_media

    @property
    def device_info(self) -> DeviceInfo:
        return self._attr_device_info

    @property
    def stops_on_pause(self) -> bool:
        return self._attr_stops_on_pause

    @property
    def needs_poll(self) -> bool:
        return self._attr_needs_poll

    @property
    def poll_interval(self) -> int:
        return self._attr_poll_interval

    @property
    def playback_methods(self) -> set[PlaybackMethod]:
        return {PlaybackMethod.PLAYER_QUEUE, PlaybackMethod.CONTINUOUS}

    @property
    def playback_quality_codecs(self) -> dict[PlaybackQuality, ContentType]:
        return {
            PlaybackQuality.LOSSLESS_UNCOMPRESSED: ContentType.WAV,
            PlaybackQuality.LOSSLESS_COMPRESSED: ContentType.FLAC,
            PlaybackQuality.COMPRESSED: ContentType.MP3,
        }

    @property
    def live_source_codecs(self) -> dict[PlaybackQuality, ContentType]:
        return {
            PlaybackQuality.LOSSLESS_UNCOMPRESSED: ContentType.WAV,
            **self.playback_quality_codecs,
        }

    @property
    def default_live_source_quality(self) -> PlaybackQuality | None:
        return None

    async def on_attach(self, player: Any) -> None:
        return

    async def on_detach(self) -> None:
        callbacks, self._on_detach_callbacks = self._on_detach_callbacks, []
        for callback in callbacks:
            callback()

    def set_player(self, player: Any) -> None:
        self._player = player

    def update_state(self, force_update: bool = False, signal_event: bool = True) -> None:
        if self._player is None:
            self.mass.players.on_unattached_protocol_update(self)
            return
        self._player.update_state(force_update=force_update, signal_event=signal_event)


class Provider:
    def __init__(
        self,
        mass: Any,
        manifest: Any,
        config: Any,
        supported_features: set[ProviderFeature] | None = None,
    ) -> None:
        self.mass = mass
        self.manifest = manifest
        self.config = config
        self._supported_features = supported_features or set()
        self.logger = _LOGGER.getChild(manifest.domain)
        self.available = False
        self.unloading = False

    @property
    def instance_id(self) -> str:
        return self.config.instance_id

    def get_config_value(self, key: str, default: Any = None) -> Any:
        return self.config.get_value(key, default)

    def get_setup_value(self, key: str, default: Any = None) -> Any:
        setup_data = self.mass.config.get(f"providers/{self.instance_id}/setup_data") or {}
        if key in setup_data:
            value = setup_data[key]
            return self.mass.config.decrypt_string(value) if isinstance(value, str) else value
        return self.get_config_value(key, default)

    async def unload(self, is_removed: bool = False) -> None:
        return


class PlayerProvider(Provider):
    def get_protocol(self, protocol_id: str, raise_unavailable: bool = False) -> Any:
        return self.mass.players.get_protocol(protocol_id)


def install() -> None:
    """Register the stand-in modules under the real module names."""

    def module(name: str, **attrs: Any) -> types.ModuleType:
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        sys.modules[name] = mod
        return mod

    module("music_assistant_models")
    module(
        "music_assistant_models.enums",
        ContentType=ContentType,
        IdentifierType=IdentifierType,
        PlaybackState=PlaybackState,
        PlayerFeature=PlayerFeature,
        PlayerType=PlayerType,
        ProtocolRole=ProtocolRole,
        ConfigEntryType=ConfigEntryType,
        ProviderFeature=ProviderFeature,
        MediaType=MediaType,
    )
    module(
        "music_assistant_models.errors",
        MusicAssistantError=MusicAssistantError,
        PlayerCommandFailed=PlayerCommandFailed,
        UnplayableMediaError=UnplayableMediaError,
        PlayerUnavailableError=PlayerUnavailableError,
    )
    module("music_assistant_models.player", DeviceInfo=DeviceInfo, PlayerMedia=PlayerMedia)
    module("music_assistant_models.config_entries", ConfigEntry=ConfigEntry)
    module("music_assistant_models.provider")
    module("music_assistant")
    module(
        "music_assistant.constants",
        PlaybackMethod=PlaybackMethod,
        PlaybackQuality=PlaybackQuality,
    )
    module("music_assistant.models")
    module("music_assistant.models.player_protocol", PlayerProtocol=PlayerProtocol)
    module("music_assistant.models.player_provider", PlayerProvider=PlayerProvider)
    module("music_assistant.models.setup_flow", SetupFlowError=SetupFlowError)
    module("music_assistant.mass")
