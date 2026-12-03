"""LG Music Flow player provider."""
from __future__ import annotations

import asyncio
from typing import Any

from music_assistant.models.player_provider import PlayerProvider

from .constants import CONF_HOSTS, CONF_STREAM_PORT, DEFAULT_HOSTS, DEFAULT_STREAM_PORT, POLL_INTERVAL
from .player import LGMusicFlowProtocol
from .stream import LGMusicFlowStreamManager


class LGMusicFlowProvider(PlayerProvider):
    """Reach LG Music Flow devices and register one native protocol per device."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._lg_protocols: dict[str, LGMusicFlowProtocol] = {}
        self._poll_task: asyncio.Task[None] | None = None
        self.stream_manager: LGMusicFlowStreamManager | None = None

    def _value(self, key: str, default: Any) -> Any:
        """Read setup data on new MA versions, with config-value fallback."""
        setup_data = getattr(self.config, "setup_data", None)
        if isinstance(setup_data, dict) and key in setup_data:
            return setup_data[key]
        value = self.config.get_value(key)
        return default if value is None else value

    async def handle_async_init(self) -> None:
        """Start one provider-wide H5 compatibility stream server."""
        port = int(self._value(CONF_STREAM_PORT, DEFAULT_STREAM_PORT))
        self.stream_manager = LGMusicFlowStreamManager(port=port, session=self.mass.http_session)
        await self.stream_manager.async_start()
        self.logger.info("LG Music Flow compatibility server listening on port %s", port)

    async def discover_players(self) -> None:
        """Register manually configured speakers."""
        hosts_value = str(self._value(CONF_HOSTS, DEFAULT_HOSTS))
        for host in (item.strip() for item in hosts_value.split(",")):
            if not host or host in self._lg_protocols:
                continue
            # Read identity before registration, but do not publish state before attach.
            protocol = await LGMusicFlowProtocol.create(self, host)
            self._lg_protocols[host] = protocol
            await self.mass.players.register(protocol)
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_loop(), name="lg_musicflow_poll")

    async def _poll_loop(self) -> None:
        """Refresh device state until the provider unloads."""
        try:
            while True:
                await asyncio.sleep(POLL_INTERVAL)
                await asyncio.gather(
                    *(protocol.refresh() for protocol in self._lg_protocols.values()),
                    return_exceptions=True,
                )
        except asyncio.CancelledError:
            raise

    async def unload(self, is_removed: bool = False) -> None:
        """Unload protocols and shared server."""
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            self._poll_task = None
        for protocol in tuple(self._lg_protocols.values()):
            await protocol.close()
            await self.mass.players.unregister(protocol.protocol_id)
        self._lg_protocols.clear()
        if self.stream_manager is not None:
            await self.stream_manager.async_stop()
            self.stream_manager = None
        await super().unload(is_removed)
