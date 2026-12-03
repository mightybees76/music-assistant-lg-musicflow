"""LG Music Flow player provider."""
from __future__ import annotations

from typing import Any

from music_assistant.models.player_provider import PlayerProvider
from music_assistant_models.config_entries import ConfigEntry, ConfigValueType

from .player import LGMusicFlowProtocol
from .stream import LGMusicFlowStreamManager

CONF_HOSTS = "hosts"
CONF_STREAM_PORT = "stream_port"
DEFAULT_HOSTS = "192.168.1.76,192.168.1.75"


class LGMusicFlowProvider(PlayerProvider):
    """Reach LG Music Flow devices and register one native protocol per device."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.stream_manager: LGMusicFlowStreamManager | None = None
        self.protocols: dict[str, LGMusicFlowProtocol] = {}

    async def loaded_in_mass(self) -> None:
        """Start the single provider-wide stream server."""
        await super().loaded_in_mass()
        port = int(self.config.get_value(CONF_STREAM_PORT) or 8192)
        self.stream_manager = LGMusicFlowStreamManager(
            port=port,
            session=self.mass.http_session,
        )
        await self.stream_manager.async_start()

    async def discover_players(self) -> None:
        """Register manually configured speakers.

        MA invokes this after load and when discovery should be retried. UDP
        discovery will replace manual host configuration in a later version.
        """
        hosts_value = str(self.config.get_value(CONF_HOSTS) or DEFAULT_HOSTS)
        for host in (item.strip() for item in hosts_value.split(",")):
            if not host or host in self.protocols:
                continue
            protocol = LGMusicFlowProtocol(self, host)
            await protocol.refresh()
            self.protocols[host] = protocol
            await self.mass.players.register(protocol)

    async def unload(self, is_removed: bool = False) -> None:
        """Unload protocols and shared server."""
        for protocol in tuple(self.protocols.values()):
            await protocol.close()
            await self.mass.players.unregister(protocol.protocol_id)
        self.protocols.clear()
        if self.stream_manager is not None:
            await self.stream_manager.async_stop()
            self.stream_manager = None
        await super().unload(is_removed)

    async def get_config_entries(
        self,
        action: str | None = None,
        values: dict[str, ConfigValueType] | None = None,
    ) -> tuple[ConfigEntry, ...]:
        """Return provider configuration."""
        return (
            ConfigEntry(
                key=CONF_HOSTS,
                type=ConfigValueType.STRING,
                label="Speaker IP addresses",
                description="Comma-separated addresses, e.g. 192.168.1.76,192.168.1.75",
                required=True,
                default_value=DEFAULT_HOSTS,
            ),
            ConfigEntry(
                key=CONF_STREAM_PORT,
                type=ConfigValueType.INTEGER,
                label="Compatibility stream port",
                description="One provider-wide H5 HTTP compatibility server.",
                required=True,
                default_value=8192,
            ),
        )
