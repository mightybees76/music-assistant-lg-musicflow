"""Native LG Music Flow PlayerProtocol."""
from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

from music_assistant.models.player import PlayerMedia, PlayerProtocol
from music_assistant_models.enums import (
    IdentifierType,
    PlaybackState,
    PlayerFeature,
    PlayerType,
    ProtocolRole,
)
from music_assistant_models.player import DeviceInfo

from .client import LGMusicFlowClient
from .exceptions import LGMusicFlowError

if TYPE_CHECKING:
    from .provider import LGMusicFlowProvider

_LOGGER = logging.getLogger(__name__)
FEATURES = {
    PlayerFeature.PLAY_MEDIA,
    PlayerFeature.PAUSE,
    PlayerFeature.VOLUME_SET,
    PlayerFeature.VOLUME_MUTE,
}


def _normalize_mac(value: str | None) -> str | None:
    if not value:
        return None
    compact = re.sub(r"[^0-9A-Fa-f]", "", value).upper()
    if len(compact) != 12:
        return None
    return ":".join(compact[index:index + 2] for index in range(0, 12, 2))


def _details(info: dict[str, Any]) -> dict[str, Any]:
    nested = info.get("info")
    return nested if isinstance(nested, dict) else info


class LGMusicFlowProtocol(PlayerProtocol):
    """One native LG Music Flow endpoint."""

    @classmethod
    async def create(cls, provider: LGMusicFlowProvider, host: str) -> LGMusicFlowProtocol:
        """Read stable identity before constructing the protocol."""
        client = LGMusicFlowClient(host)
        try:
            info = await client.async_get_product_info()
        except LGMusicFlowError:
            info = {}
        details = _details(info)
        mac = _normalize_mac(
            details.get("wirelessmac")
            or details.get("wiredmac")
            or info.get("wirelessmac")
            or info.get("wiredmac")
        )
        uuid = str(details.get("uuid") or info.get("uuid") or "").strip() or None
        stable = (mac or uuid or host).replace(":", "").replace(".", "_").lower()
        return cls(provider, host, f"lg_musicflow_{stable}", client, info, mac, uuid)

    def __init__(
        self,
        provider: LGMusicFlowProvider,
        host: str,
        protocol_id: str,
        client: LGMusicFlowClient,
        info: dict[str, Any],
        mac: str | None,
        uuid: str | None,
    ) -> None:
        super().__init__(provider, protocol_id)
        self.host = host
        self.client = client
        details = _details(info)
        self._attr_role = ProtocolRole.NATIVE
        self._attr_type = PlayerType.PLAYER
        self._attr_name = (
            details.get("name") or details.get("petname") or info.get("petname") or f"LG Music Flow {host}"
        )
        self._attr_supported_features = FEATURES
        self._attr_available = bool(info)
        self._attr_device_info = DeviceInfo(
            model=str(details.get("modelname") or info.get("modelname") or "Music Flow H5"),
            manufacturer="LG",
            ip_address=host,
        )
        if mac:
            self._attr_device_info.add_identifier(IdentifierType.MAC_ADDRESS, mac)
        if uuid:
            self._attr_device_info.add_identifier(IdentifierType.UUID, uuid)

    @property
    def requires_flow_mode(self) -> bool:
        """Require one continuous MA flow stream across queue track changes."""
        return True

    async def on_attach(self) -> None:
        """Publish current state after the controller attaches the protocol."""
        await self.refresh()

    async def on_detach(self) -> None:
        await self.client.async_close()

    async def close(self) -> None:
        await self.client.async_close()

    async def refresh(self) -> None:
        """Poll device state and publish protocol attributes."""
        try:
            info = await self.client.async_get_product_info()
            status = await self.client.async_get_status()
        except LGMusicFlowError as err:
            _LOGGER.debug("LG Music Flow %s unavailable: %s", self.host, err)
            self._attr_available = False
            self.update_state()
            return
        self._attr_available = True
        details = _details(info)
        self._attr_name = details.get("name") or details.get("petname") or info.get("petname") or self._attr_name
        if (volume := details.get("vol")) is not None:
            self._attr_volume_level = int(volume)
        if (mute := details.get("mute")) is not None:
            self._attr_volume_muted = bool(mute)
        state = status.get("play", {}).get("playing")
        self._attr_playback_state = {0: PlaybackState.PLAYING, 1: PlaybackState.PAUSED}.get(state, PlaybackState.IDLE)
        self.update_state()

    async def play_media(self, media: PlayerMedia) -> None:
        """Prepare the H5-compatible MA flow stream and start playback."""
        manager = self.provider.stream_manager
        if manager is None:
            raise RuntimeError("LG Music Flow stream manager is not running")
        source_url = media.uri
        duration = max(0, int(getattr(media, "duration", 0) or 0))
        prepared = await manager.async_prepare(
            source_url,
            allowed_host=self.host,
            content_type_hint="audio/mpeg",
            duration=duration,
        )
        await self.client.async_play_media(
            prepared.url,
            title=getattr(media, "title", None) or "Music Assistant",
            artist=getattr(media, "artist", None) or "",
            duration=duration,
            object_id=prepared.object_id,
        )
        self._attr_current_media = media
        await self.refresh()

    async def play(self) -> None:
        await self.client.async_media_play()

    async def pause(self) -> None:
        await self.client.async_media_pause()

    async def stop(self) -> None:
        await self.client.async_media_stop()

    async def volume_set(self, volume_level: int) -> None:
        await self.client.async_set_volume(volume_level)
        self._attr_volume_level = volume_level
        self.update_state()

    async def volume_mute(self, muted: bool) -> None:
        await self.client.async_set_mute(muted)
        self._attr_volume_muted = muted
        self.update_state()
