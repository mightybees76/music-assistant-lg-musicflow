"""LG Music Flow player provider."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

from music_assistant_models.errors import PlayerCommandFailed

from music_assistant.models.player_provider import PlayerProvider

from .client import LGMusicFlowClient
from .constants import (
    ATTACH_CHECK_DELAY,
    CONF_EQUALISE_GROUP_VOLUME,
    CONF_HOSTS,
    CONF_IDLE_STANDBY,
    CONF_STREAM_PORT,
    DEFAULT_EQUALISE_GROUP_VOLUME,
    DEFAULT_HOSTS,
    DEFAULT_IDLE_STANDBY,
    DEFAULT_STREAM_PORT,
    GROUP_SETTLE_DELAY,
    IDENTITY_RETRY_INITIAL,
    IDENTITY_RETRY_MAX,
)
from .exceptions import LGMusicFlowError
from .grouping import GroupSlave, build_grinfo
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
        self.equalise_group_volume = DEFAULT_EQUALISE_GROUP_VOLUME
        # protocol objects by speaker address; kept while the provider is loaded so a
        # protocol that is detached (player disabled) can be registered again
        self._protocols_by_host: dict[str, LGMusicFlowProtocol] = {}
        # speakers whose identity could not be read yet: host -> (next attempt, delay)
        self._pending: dict[str, tuple[float, float]] = {}
        self._discovery_lock = asyncio.Lock()
        self._retry_task: asyncio.Task[None] | None = None
        self._attach_checks: set[asyncio.Task[None]] = set()
        # one grouping change at a time, across all speakers
        self._group_lock = asyncio.Lock()
        # native groups (leader, members) whose volumes were equalised since they formed
        self._equalised: set[tuple[str, frozenset[str]]] = set()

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
        self.equalise_group_volume = (
            self.get_setup_value(CONF_EQUALISE_GROUP_VOLUME, DEFAULT_EQUALISE_GROUP_VOLUME) is True
        )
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
            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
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
        result = await self._async_read_identity(host)
        if result is None:
            self._defer(host)
            return
        identity, product_info = result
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
        # the group and (until the settings report it) the volume, known before MA polls
        protocol.apply_product_info(product_info)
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

    async def _async_read_identity(
        self, host: str
    ) -> tuple[SpeakerIdentity, dict[str, Any]] | None:
        """Read the stable identity of one speaker, with its PRODUCT_INFO response."""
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
            return None
        return identity, product_info

    def _defer(self, host: str) -> None:
        """Schedule another identity attempt for a speaker, backing off."""
        _, previous = self._pending.get(host, (0.0, 0.0))
        delay = IDENTITY_RETRY_INITIAL if previous == 0.0 else min(previous * 2, IDENTITY_RETRY_MAX)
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

    # -------------------------------------------------------------------- grouping

    @property
    def speakers(self) -> tuple[LGMusicFlowProtocol, ...]:
        """Return the protocols of all set-up speakers."""
        return tuple(self._protocols_by_host.values())

    def publish_group_state(self) -> None:
        """Publish every speaker, so Music Assistant re-derives leaders and members."""
        for protocol in self.speakers:
            protocol.update_state()

    async def async_set_group_members(
        self,
        leader: LGMusicFlowProtocol,
        add: list[str],
        remove: list[str],
    ) -> None:
        """
        Form, change or dissolve the native LG group `leader` leads.

        Only the commands seen from the LG app are used: GROUP_DESTROY for each speaker
        that leaves (or the whole group when it ends), then GROUP_SET with the complete
        definition to the slaves and the leader, in that order. The result is read back
        from the speakers and must match. The speakers' groups are read fresh first: the
        cached view can be up to a minute old, and a change made outside Music Assistant
        (the LG app, a restart) must not be mistaken for the group that is wanted.
        """
        async with self._group_lock:
            await self._async_read_topologies(list(self.speakers))
            await self._async_apply_group_locked(leader, add, remove)

    async def _async_apply_group_locked(
        self,
        leader: LGMusicFlowProtocol,
        add: list[str],
        remove: list[str],
    ) -> None:
        """Change the group `leader` leads, from fresh topologies (group lock held)."""
        by_id = {protocol.protocol_id: protocol for protocol in self.speakers}
        for player_id in (*add, *remove):
            if player_id not in by_id:
                self.logger.warning("%s is not an LG Music Flow speaker; ignored", player_id)
        current = [by_id[pid] for pid in leader.group_members[1:] if pid in by_id]
        if leader.protocol_id in remove:
            new: list[LGMusicFlowProtocol] = []
        else:
            wanted = [*current, *(by_id[pid] for pid in add if pid in by_id)]
            new = [
                protocol
                for protocol in dict.fromkeys(wanted)
                if protocol is not leader and protocol.protocol_id not in remove
            ]
        if not new and not current and not leader.topology.grouped:
            return  # nothing to dissolve
        if new and new == current and leader.topology.master:
            return  # already exactly this group
        if new and leader.identity.bt_mac is None:
            raise PlayerCommandFailed(
                f"{leader.label} did not report a Bluetooth MAC address, which a native "
                "LG group definition needs"
            )
        leaving = [protocol for protocol in current if protocol not in new]
        if not new:
            leaving = [leader, *current] if (current or leader.topology.grouped) else []
        else:
            # speakers that are in another group leave it first
            leaving += [
                protocol
                for protocol in (*new, leader)
                if protocol not in current
                and protocol.topology.grouped
                and not (protocol is leader and leader.topology.master)
            ]
        involved = list(dict.fromkeys([leader, *current, *new, *leaving]))
        self.logger.info(
            "Native LG group of %s: %s",
            leader.label,
            ", ".join(protocol.label for protocol in new) or "dissolved",
        )
        try:
            for protocol in leaving:
                await protocol.async_group_command(protocol.client.async_group_destroy)
            if new:
                grinfo = build_grinfo(
                    leader.host,
                    leader.identity.name,
                    leader.identity.bt_mac or "",
                    [GroupSlave(protocol.host, protocol.identity.model) for protocol in new],
                )
                for protocol in new:
                    # a slave plays the leader's audio: its own stream object goes
                    await protocol.async_release_stream()
                    await protocol.async_group_command(protocol.client.async_group_set, grinfo)
                await leader.async_group_command(leader.client.async_group_set, grinfo)
        except LGMusicFlowError as err:
            await self._async_read_topologies(involved)
            raise PlayerCommandFailed(f"Grouping {leader.label} failed: {err}") from err
        await asyncio.sleep(GROUP_SETTLE_DELAY)
        await self._async_read_topologies(involved)
        reported = set(leader.group_members[1:])
        if reported != {protocol.protocol_id for protocol in new}:
            raise PlayerCommandFailed(
                f"The speakers did not report the requested group for {leader.label} "
                f"(leader {leader.topology}, members {sorted(reported)})"
            )
        joined = [protocol for protocol in new if protocol not in current]
        if self.equalise_group_volume and joined:
            if await self._async_equalise_volume([leader, *new]):
                self._equalised.add(self._group_key(leader))

    @staticmethod
    def _group_key(leader: LGMusicFlowProtocol) -> tuple[str, frozenset[str]]:
        return leader.protocol_id, frozenset(leader.group_members[1:])

    def forget_equalised(self, protocol_id: str) -> None:
        """Forget the equalising of every group a speaker whose group changed was part of."""
        self._equalised = {
            key for key in self._equalised if protocol_id != key[0] and protocol_id not in key[1]
        }

    async def async_equalise_before_play(self, leader: LGMusicFlowProtocol) -> None:
        """
        Equalise a native group at its first playback since the provider saw it form.

        That covers a group that already existed when the provider started (LG groups
        survive restarts) and one formed with the LG app, which Music Assistant never asks
        the provider to form. Only once per group: pause and resume restart playback, and
        a speaker adjusted during the session keeps its level until the group changes.
        """
        if not self.equalise_group_volume or not leader.group_members:
            return
        async with self._group_lock:
            key = self._group_key(leader)
            if not leader.group_members or key in self._equalised:
                return
            by_id = {protocol.protocol_id: protocol for protocol in self.speakers}
            members = [by_id[pid] for pid in leader.group_members[1:] if pid in by_id]
            if await self._async_equalise_volume([leader, *members]):
                self._equalised.add(key)

    async def _async_equalise_volume(self, protocols: list[LGMusicFlowProtocol]) -> bool:
        """
        Set every speaker of a group to the lowest of their volumes.

        Returns False when no volume is known yet (so it is tried again later).
        """
        levels = [p.volume_level for p in protocols if p.volume_level is not None]
        if not levels:
            self.logger.debug("Group volumes are not known yet; not equalised")
            return False
        lowest = min(levels)
        self.logger.info(
            "Equalising the volume of %s to %s (the lowest)",
            ", ".join(protocol.label for protocol in protocols),
            lowest,
        )
        for protocol in protocols:
            if protocol.volume_level == lowest:
                continue
            try:
                await protocol.volume_set(lowest)
            except PlayerCommandFailed as err:
                # the group itself is formed: a volume that could not be set is not fatal
                self.logger.warning("Could not set the volume of %s: %s", protocol.label, err)
        return True

    async def async_prepare_group_for_play(self, leader: LGMusicFlowProtocol) -> None:
        """
        Make sure the speaker Music Assistant plays to is the LG master of the group it expects.

        Music Assistant picks a sync group's leader from its member order and decides from
        this provider's cached view whether the members are already grouped. When that view
        is stale (a change outside Music Assistant within the last minute), the stream can go
        to a speaker that is an LG member of another master: LEDs green, playback
        progressing, silence (seen on hardware). So the groups are read fresh before every
        playback; when the target is an LG member, or its LG group differs from the one Music
        Assistant expects, the group is re-formed with the target as master before playing.
        """
        expected = leader.group_members[1:]  # Music Assistant's view, before the fresh read
        async with self._group_lock:
            await self._async_read_topologies([leader])
            if not expected and not leader.topology.grouped:
                self.logger.debug("%s is not in an LG group", leader.label)
                return  # a solo speaker: no need to wake the others
            others = [protocol for protocol in self.speakers if protocol is not leader]
            await self._async_read_topologies(others)
            by_id = {protocol.protocol_id: protocol for protocol in self.speakers}
            actual = leader.group_members[1:]
            self.logger.info(
                "LG group before playback on %s: %s",
                leader.label,
                self._describe_group(leader, by_id),
            )
            if not leader.topology.slave and set(actual) == set(expected):
                return
            wanted = ", ".join(by_id[pid].label for pid in expected if pid in by_id)
            self.logger.warning(
                "%s is %s, but Music Assistant plays to it as the leader of %s: re-forming "
                "the LG group with %s as master",
                leader.label,
                "an LG group member" if leader.topology.slave else "leading another LG group",
                wanted or "no other speaker",
                leader.label,
            )
            if expected:
                await self._async_apply_group_locked(
                    leader,
                    add=[pid for pid in expected if pid not in actual],
                    remove=[pid for pid in actual if pid not in expected],
                )
                return
            # Music Assistant plays to it alone: it leaves its group, and a master left
            # without members ends the group too
            master = next(
                (
                    protocol
                    for protocol in others
                    if protocol.topology.master
                    and protocol.topology.group_id == leader.topology.group_id
                ),
                None,
            )
            leaving = [leader]
            if master is not None and master.group_members[1:] == [leader.protocol_id]:
                leaving.append(master)
            try:
                for protocol in leaving:
                    await protocol.async_group_command(protocol.client.async_group_destroy)
            except LGMusicFlowError as err:
                raise PlayerCommandFailed(
                    f"Could not take {leader.label} out of its LG group: {err}"
                ) from err
            finally:
                await asyncio.sleep(GROUP_SETTLE_DELAY)
                await self._async_read_topologies(leaving)

    @staticmethod
    def _describe_group(
        protocol: LGMusicFlowProtocol, by_id: dict[str, LGMusicFlowProtocol]
    ) -> str:
        topology = protocol.topology
        if topology.master:
            members = [by_id[pid].label for pid in protocol.group_members[1:] if pid in by_id]
            return f"LG master of {', '.join(members) or 'no reachable member'}"
        if topology.slave:
            master = next(
                (
                    other.label
                    for other in by_id.values()
                    if other.topology.master and other.topology.group_id == topology.group_id
                ),
                f"group {topology.group_id}",
            )
            return f"LG member of the group led by {master}"
        return "not in an LG group"

    async def _async_read_topologies(self, protocols: list[LGMusicFlowProtocol]) -> None:
        for protocol in protocols:
            await protocol.async_read_topology()
        self.publish_group_state()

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
