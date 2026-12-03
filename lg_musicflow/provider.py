"""LG Music Flow player provider."""
from __future__ import annotations

from typing import Any

from music_assistant.models.player_provider import PlayerProvider

from .player import LGMusicFlowProtocol
from .stream import LGMusicFlowStreamManager

CONF_HOSTS = "hosts"
CONF_STREAM_PORT = "stream_port"
DEFAULT_HOSTS = "192.168.1.76,192.168.1.75"


class LGMusicFlowProvider(PlayerProvider):
    """Reach LG Music Flow devices and register one native protocol per device."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Do not shadow PlayerProvider.protocols, which is read-only.
        self._lg_protocols: dict[str, LGMusicFlowProtocol] = {}
        self.stream_manager: LGMusicFlowStreamManager | None = None

    async def handle_async_init(self) -> None:
        """Start the single provider-wide stream server."""
        port = int(self.config.get_value(CONF_STREAM_PORT) or 8192)
        self.stream_manager = LGMusicFlowStreamManager(
            port=port,
            session=self.mass.http_session,
        )
        await self.stream_manager.async_start()

    async def discover_players(self) -> None:
        """Register manually configured speakers."""
        hosts_value = str(self.config.get_value(CONF_HOSTS) or DEFAULT_HOSTS)
        for host in (item.strip() for item in hosts_value.split(",")):
            if not host or host in self._lg_protocols:
                continue
            protocol = LGMusicFlowProtocol(self, host)
            await protocol.refresh()
            self._lg_protocols[host] = protocol
            await self.mass.players.register(protocol)

    async def unload(self, is_removed: bool = False) -> None:
        """Unload protocols and the shared stream server."""
        for protocol in tuple(self._lg_protocols.values()):
            await protocol.close()
            await self.mass.players.unregister(protocol.protocol_id)
        self._lg_protocols.clear()
        if self.stream_manager is not None:
            await self.stream_manager.async_stop()
            self.stream_manager = None
        await super().unload(is_removed)
