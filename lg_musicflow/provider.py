"""LG Music Flow player provider."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from music_assistant.models.player_provider import PlayerProvider

from .client import LGMusicFlowClient
from .constants import (
    ATTACH_CHECK_DELAY,
    CONF_HOSTS,
    CONF_IDLE_STANDBY,
    CONF_STREAM_PORT,
    DEFAULT_HOSTS,
    DEFAULT_IDLE_STANDBY,
    DEFAULT_STREAM_PORT,
    IDENTITY_RETRY_INITIAL,
    IDENTITY_RETRY_MAX,
)
from .exceptions import LGMusicFlowError
from .identity import SpeakerIdentity, parse_identity
from .player import LGMusicFlowProtocol
from .stream import LGMusicFlowStreamManager
from .validation import parse_hosts, parse_stream_port

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant


class LGMusicFlowProvider(PlayerProvider):
    """Reach the configured LG Music Flow speakers and register one native protocol each."""

    def __init__(
        self,
        mass: MusicAssistant,
        manifest: ProviderManifest,
        config: ProviderConfig,
        supported_features: set[ProviderFeature] | None = None,
    ) -> None:
        """Initialize the provider."""
        super().__init__(mass, manifest, config, supported_features)
        self.stream_manager: LGMusicFlowStreamManager | None = None
        self.hosts: list[str] = []
        self.pause_polling_when_idle = DEFAULT_IDLE_STANDBY
        # protocol objects by speaker address; kept while the provider is loaded so a
        # protocol that is detached (player disabled) can be registered again
        self._protocols_by_host: dict[str, LGMusicFlowProtocol] = {}
        # speakers whose identity could not be read yet: host -> (next attempt, delay)
        self._pending: dict[str, tuple[float, float]] = {}
        self._discovery_lock = asyncio.Lock()
        self._retry_task: asyncio.Task[None] | None = None
        self._attach_checks: set[asyncio.Task[None]] = set()

    def _read_settings(self) -> tuple[list[str], int]:
        """Read the (decrypted) setup values."""
        hosts_value = self.get_setup_value(CONF_HOSTS, DEFAULT_HOSTS)
        result = parse_hosts(hosts_value)
        if result.invalid is not None:
            self.logger.error(
                "Ignoring speaker address %r and the ones after it: only IPv4 addresses are "
                "supported. Run the provider setup again to correct it.",
                result.invalid,
            )
        port = parse_stream_port(self.get_setup_value(CONF_STREAM_PORT, DEFAULT_STREAM_PORT))
        if port is None:
            self.logger.error("Invalid stream port configured, using %s", DEFAULT_STREAM_PORT)
            port = DEFAULT_STREAM_PORT
        return result.hosts, port

    async def handle_async_init(self) -> None:
        """Start the provider-wide H5 compatibility stream server."""
        self.hosts, port = self._read_settings()
        self.pause_polling_when_idle = (
            self.get_setup_value(CONF_IDLE_STANDBY, DEFAULT_IDLE_STANDBY) is True
        )
        if self.pause_polling_when_idle:
            self.logger.info("Polling pauses while a speaker is idle (soundbar option)")
        if not self.hosts:
            self.logger.warning("No LG Music Flow speaker addresses are configured")
        self.stream_manager = LGMusicFlowStreamManager(port=port, session=self.mass.http_session)
        await self.stream_manager.async_start()

    async def discover_players(self) -> None:
        """Register every configured speaker whose protocol is not held by the controller."""
        async with self._discovery_lock:
            results = await asyncio.gather(
                *(self._async_discover_host(host) for host in self.hosts),
                return_exceptions=True,
            )
        for host, result in zip(self.hosts, results, strict=True):
            if isinstance(result, BaseException) and not isinstance(
                result, asyncio.CancelledError
            ):
                self.logger.error(
                    "Unexpected error setting up LG Music Flow %s",
                    host,
                    exc_info=result,
                )
                self._defer(host)
        self._ensure_retry_task()

    async def _async_discover_host(self, host: str) -> None:
        """Register one speaker, reading its identity first when it is not known yet."""
        if (protocol := self._protocols_by_host.get(host)) is not None:
            if self.get_protocol(protocol.protocol_id) is None:
                await self._async_register(protocol)
            return
        identity = await self._async_read_identity(host)
        if identity is None:
            self._defer(host)
            return
        for other_host, other in self._protocols_by_host.items():
            if other.protocol_id == identity.protocol_id:
                self.logger.warning(
                    "%s and %s report the same MAC address %s; only %s is used",
                    other_host,
                    host,
                    identity.mac,
                    other_host,
                )
                self._pending.pop(host, None)
                return
        protocol = LGMusicFlowProtocol(self, identity, LGMusicFlowClient(host))
        self._protocols_by_host[host] = protocol
        self._pending.pop(host, None)
        self.logger.info(
            "Registering LG Music Flow %s (%s, %s, %s)",
            identity.name,
            identity.model,
            host,
            identity.mac,
        )
        await self._async_register(protocol)

    async def _async_register(self, protocol: LGMusicFlowProtocol) -> None:
        """Register a protocol and check later that Music Assistant attached it."""
        await self.mass.players.register(protocol)
        task = asyncio.get_running_loop().create_task(
            self._async_check_attached(protocol), name=f"lg_musicflow_attach_{protocol.host}"
        )
        self._attach_checks.add(task)
        task.add_done_callback(self._attach_checks.discard)

    async def _async_check_attached(self, protocol: LGMusicFlowProtocol) -> None:
        """
        Warn when a registered speaker was not attached to a player.

        Music Assistant leaves a protocol unattached, without logging why, when the player
        it belongs to is disabled. That is typically the DLNA or Chromecast player of the
        same speaker, which the native protocol links to by MAC and IP address.
        """
        await asyncio.sleep(ATTACH_CHECK_DELAY)
        if self.unloading or self._protocols_by_host.get(protocol.host) is not protocol:
            return
        if protocol.player is not None:
            self.logger.debug(
                "LG Music Flow %s (%s) is attached to player %s",
                protocol.name,
                protocol.host,
                getattr(protocol.player, "player_id", "?"),
            )
            return
        self.logger.warning(
            "LG Music Flow %s (%s, %s) was registered but Music Assistant did not attach it "
            "to a player. This usually means the player it belongs to is disabled, for example "
            "a disabled DLNA or Chromecast player of the same speaker: enable that player under "
            "Settings > Players (to stop DLNA or Chromecast being used, switch off just that "
            "output in the player's settings instead of disabling the player).",
            protocol.name,
            protocol.host,
            protocol.identity.mac,
        )

    async def _async_read_identity(self, host: str) -> SpeakerIdentity | None:
        """Read the stable identity of one speaker (one PRODUCT_INFO request)."""
        client = LGMusicFlowClient(host)
        try:
            product_info = await client.async_get_product_info()
        except LGMusicFlowError as err:
            self.logger.info("LG Music Flow %s is not reachable yet: %s", host, err)
            return None
        finally:
            await client.async_close()
        identity = parse_identity(host, product_info)
        if identity is None:
            self.logger.warning(
                "LG Music Flow %s did not report a MAC address; it is not registered "
                "until it does (PRODUCT_INFO keys: %s)",
                host,
                sorted(product_info),
            )
        return identity

    def _defer(self, host: str) -> None:
        """Schedule another identity attempt for a speaker, backing off."""
        _, previous = self._pending.get(host, (0.0, 0.0))
        delay = (
            IDENTITY_RETRY_INITIAL if previous == 0.0 else min(previous * 2, IDENTITY_RETRY_MAX)
        )
        self._pending[host] = (time.monotonic() + delay, delay)

    def _ensure_retry_task(self) -> None:
        if not self._pending or self.unloading:
            return
        if self._retry_task is not None and not self._retry_task.done():
            return
        self._retry_task = asyncio.get_running_loop().create_task(
            self._async_retry_loop(), name="lg_musicflow_identity_retry"
        )

    async def _async_retry_loop(self) -> None:
        """Retry speakers whose identity is not known until all are registered."""
        while self._pending and not self.unloading:
            next_attempt = min(attempt for attempt, _ in self._pending.values())
            await asyncio.sleep(max(1.0, next_attempt - time.monotonic()))
            now = time.monotonic()
            due = [host for host, (attempt, _) in self._pending.items() if attempt <= now]
            async with self._discovery_lock:
                for host in due:
                    if host not in self._pending or self.unloading:
                        continue
                    try:
                        await self._async_discover_host(host)
                    except Exception:
                        self.logger.exception("Unexpected error setting up LG Music Flow %s", host)
                        self._defer(host)

    async def unload(self, is_removed: bool = False) -> None:
        """Stop background work, close speaker connections and the stream server."""
        for task in tuple(self._attach_checks):
            task.cancel()
        self._attach_checks.clear()
        if self._retry_task is not None:
            self._retry_task.cancel()
            try:
                await self._retry_task
            except asyncio.CancelledError:
                pass
            self._retry_task = None
        for protocol in tuple(self._protocols_by_host.values()):
            try:
                await protocol.close()
            except Exception:
                self.logger.exception("Error closing LG Music Flow %s", protocol.host)
            await self.mass.players.unregister(protocol.protocol_id)
        self._protocols_by_host.clear()
        self._pending.clear()
        if self.stream_manager is not None:
            await self.stream_manager.async_stop()
            self.stream_manager = None
        await super().unload(is_removed)
