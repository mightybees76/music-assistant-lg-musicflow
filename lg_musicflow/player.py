"""Native LG Music Flow PlayerProtocol for Music Assistant."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

from music_assistant_models.enums import (
    ContentType,
    IdentifierType,
    PlaybackState,
    PlayerFeature,
    PlayerType,
    ProtocolRole,
)
from music_assistant_models.errors import PlayerCommandFailed, UnplayableMediaError
from music_assistant_models.player import DeviceInfo

from music_assistant.constants import PlaybackMethod, PlaybackQuality
from music_assistant.models.player_protocol import PlayerProtocol

from .constants import (
    NATIVE_VOLUME_MAX,
    POLL_INTERVAL,
    POLL_INTERVAL_UNAVAILABLE,
    STATE_BUFFERING,
    STATE_PAUSED,
    STATE_PLAYING,
    TOPOLOGY_REFRESH_POLLS,
)
from .exceptions import LGMusicFlowError
from .grouping import Topology, parse_topology
from .stream import LGMusicFlowStreamError, UnsupportedStreamFormatError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from music_assistant_models.player import PlayerMedia

    from music_assistant.models.player import Player

    from .client import LGMusicFlowClient
    from .identity import SpeakerIdentity
    from .provider import LGMusicFlowProvider

FEATURES = frozenset(
    {
        PlayerFeature.PLAY_MEDIA,
        PlayerFeature.PAUSE,
        PlayerFeature.VOLUME_SET,
        PlayerFeature.VOLUME_MUTE,
        PlayerFeature.SET_MEMBERS,
    }
)
# The H5 only plays MP3 through the compatibility server; every quality level, live
# source and radio stream resolves to this codec.
_MP3_ONLY = {PlaybackQuality.COMPRESSED: ContentType.MP3}


def map_playback_state(code: object) -> PlaybackState:
    """
    Map a PLAY_INFO "playing" code to a Music Assistant playback state.

    Buffering (4) is reported as playing: Music Assistant has no buffering state, and
    reporting idle right after a play request reads as the end of playback.
    """
    if code in (STATE_PLAYING, STATE_BUFFERING):
        return PlaybackState.PLAYING
    if code == STATE_PAUSED:
        return PlaybackState.PAUSED
    return PlaybackState.IDLE


def native_to_volume(value: object) -> int | None:
    """Convert a native volume value to Music Assistant's 0..100 scale."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        native = float(value)
    except ValueError:
        return None
    return max(0, min(100, round(native * 100 / NATIVE_VOLUME_MAX)))


def volume_to_native(volume_level: int) -> int:
    """Convert Music Assistant's 0..100 volume to the native scale."""
    return max(0, min(NATIVE_VOLUME_MAX, round(volume_level * NATIVE_VOLUME_MAX / 100)))


def build_device_info(identity: SpeakerIdentity) -> DeviceInfo:
    """
    Build the device info Music Assistant links protocols with.

    DeviceInfo takes no ip_address argument in this Music Assistant version: the IP
    address and MAC address are identifiers. The DLNA renderer of the same H5 reports
    its IP address and Music Assistant resolves the MAC via ARP, so both protocols meet
    on the MAC address.
    """
    device_info = DeviceInfo(
        model=identity.model,
        manufacturer="LG Electronics",
        software_version=identity.software_version,
    )
    device_info.add_identifier(IdentifierType.MAC_ADDRESS, identity.mac)
    device_info.add_identifier(IdentifierType.IP_ADDRESS, identity.host)
    if identity.uuid:
        device_info.add_identifier(IdentifierType.UUID, identity.uuid)
    return device_info


class LGMusicFlowProtocol(PlayerProtocol):
    """One LG Music Flow speaker on its native controller protocol."""

    _attr_role = ProtocolRole.NATIVE
    _attr_type = PlayerType.PLAYER
    _attr_needs_poll = True
    # The H5 closes its HTTP connection as soon as it pauses (observed on hardware). It can
    # not resume a continuous stream at that offset, so Music Assistant stops it instead of
    # pausing, shows the queue as paused and resumes by restarting the stream where it was.
    _attr_stops_on_pause = True

    def __init__(
        self,
        provider: LGMusicFlowProvider,
        identity: SpeakerIdentity,
        client: LGMusicFlowClient,
        topology: Topology | None = None,
    ) -> None:
        """Initialize the protocol from an identity (and topology) read during discovery."""
        super().__init__(provider, identity.protocol_id)
        self.identity = identity
        self.host = identity.host
        self.client = client
        self._lg_provider = provider
        # held across every multi-command transaction; the client's own lock only
        # protects one command
        self._transaction_lock = asyncio.Lock()
        self._refresh_task: asyncio.Task[None] | None = None
        self._current_object_id: str | None = None
        self._unavailable_since: float | None = None
        # polling suspended (and the connection closed) while idle; see needs_poll
        self._idle_suspended = False
        # the native LG group this speaker reports (PRODUCT_INFO groupid/spktype)
        self.topology = topology or Topology()
        self._polls_since_topology = 0
        # whether SETTING_INFO_REQ carries the volume; until it does, PRODUCT_INFO's is used
        self._settings_report_volume = False
        self._attr_name = identity.name
        self._attr_supported_features = set(FEATURES)
        self._attr_device_info = build_device_info(identity)

    # ---------------------------------------------------------------- capabilities

    @property
    def playback_methods(self) -> set[PlaybackMethod]:
        """Play a queue as one continuous (Flow Mode) stream only."""
        return {PlaybackMethod.CONTINUOUS}

    @property
    def playback_quality_codecs(self) -> dict[PlaybackQuality, ContentType]:
        """Stream MP3 only."""
        return dict(_MP3_ONLY)

    @property
    def live_source_codecs(self) -> dict[PlaybackQuality, ContentType]:
        """Stream live sources (such as Spotify Connect) as MP3 only."""
        return dict(_MP3_ONLY)

    @property
    def default_live_source_quality(self) -> PlaybackQuality | None:
        """Stream live sources as MP3 by default."""
        return PlaybackQuality.COMPRESSED

    @property
    def needs_poll(self) -> bool:
        """
        Poll, unless polling is suspended while idle.

        With the provider's "pause polling when idle" option (for soundbars, which a
        connection keeps awake), polling stops and the connection is closed once the
        speaker is idle, and resumes with the next command from Music Assistant.
        """
        return not self._idle_suspended

    @property
    def idle_suspended(self) -> bool:
        """Return whether polling is suspended because the speaker is idle."""
        return self._idle_suspended

    def _resume_polling(self) -> None:
        if self._idle_suspended:
            self.logger.debug("Resuming polling of %s", self.label)
            self._idle_suspended = False

    @property
    def poll_interval(self) -> int:
        """Poll often while reachable, back off while unreachable."""
        return POLL_INTERVAL if self._attr_available else POLL_INTERVAL_UNAVAILABLE

    # -------------------------------------------------------------------- grouping

    @property
    def group_members(self) -> list[str]:
        """
        Return the leader and its slaves while this speaker leads a native LG group.

        Slaves are the speakers of this provider that report this speaker's group id as
        slaves. Empty when this speaker leads no group (Music Assistant's convention).
        """
        if not self.topology.master:
            return []
        slaves = [
            protocol.protocol_id
            for protocol in self._lg_provider.speakers
            if protocol is not self
            and protocol.topology.slave
            and protocol.topology.group_id == self.topology.group_id
        ]
        return [self.protocol_id, *slaves] if slaves else []

    @property
    def can_group_with(self) -> set[str]:
        """Every LG Music Flow speaker of this provider can join a native group."""
        return {self._lg_provider.instance_id}

    @property
    def prefer_native_grouping(self) -> bool:
        """Group with LG's own multiroom (in sync) before any audio protocol of the player."""
        return True

    async def set_members(
        self,
        player_ids_to_add: list[str] | None = None,
        player_ids_to_remove: list[str] | None = None,
    ) -> None:
        """Form, change or dissolve the native LG group this speaker leads."""
        await self._lg_provider.async_set_group_members(
            self, player_ids_to_add or [], player_ids_to_remove or []
        )

    def apply_product_info(self, product_info: dict[str, Any]) -> bool:
        """
        Take the group and, when the settings do not report it, the volume from PRODUCT_INFO.

        The working Home Assistant integration read the volume from SETTING_INFO_REQ with
        PRODUCT_INFO info.vol as its fallback; on the H5 the settings reply was seen to leave
        Music Assistant without a volume until it set one. Returns whether the group changed.
        """
        self.logger.debug("LG Music Flow %s PRODUCT_INFO: %s", self.host, product_info)
        info = product_info.get("info")
        details = info if isinstance(info, dict) else {}
        if (
            not self._settings_report_volume
            and (volume := native_to_volume(details.get("vol"))) is not None
        ):
            self._attr_volume_level = volume
        return self.set_topology(parse_topology(product_info))

    def set_topology(self, topology: Topology) -> bool:
        """Store a topology read from the speaker; return whether it changed."""
        if topology == self.topology:
            return False
        self.logger.debug("%s topology: %s", self.label, topology)
        self.topology = topology
        # its group changed: equalise that group again at its next playback
        self._lg_provider.forget_equalised(self.protocol_id)
        return True

    async def async_read_topology(self) -> bool:
        """Read the topology now (PRODUCT_INFO); return whether it changed."""
        async with self._transaction_lock:
            try:
                info = await self.client.async_get_product_info()
            except LGMusicFlowError as err:
                self.logger.debug("Could not read the group of %s: %s", self.label, err)
                return False
            self._polls_since_topology = 0
            return self.apply_product_info(info)

    async def async_group_command(
        self, command: Callable[..., Awaitable[None]], *args: Any
    ) -> None:
        """Run a grouping command inside the transaction lock (raises LGMusicFlowError)."""
        async with self._transaction_lock:
            self._resume_polling()
            await command(*args)

    async def async_release_stream(self) -> None:
        """Release the stream object (a speaker joining a group as a slave)."""
        async with self._transaction_lock:
            await self._async_release_stream()

    @property
    def label(self) -> str:
        """Return the name to log with: the Music Assistant player name once attached."""
        if (player := self.player) is not None and (name := getattr(player, "name", None)):
            return str(name)
        return self.name or self.host

    @property
    def current_object_id(self) -> str | None:
        """Return the id of the stream object the speaker was last handed."""
        return self._current_object_id

    # ------------------------------------------------------------------- lifecycle

    async def on_attach(self, player: Player) -> None:
        """Publish the current state once attached to its player."""
        await super().on_attach(player)
        self._schedule_refresh()

    async def on_detach(self) -> None:
        """Release the stream object and the control connection."""
        await super().on_detach()
        await self.close()

    async def close(self) -> None:
        """Stop background work and close the connection (provider unload)."""
        if self._refresh_task is not None and not self._refresh_task.done():
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except asyncio.CancelledError:
                pass
        self._refresh_task = None
        await self._async_release_stream()
        await self.client.async_close()

    async def poll(self) -> None:
        """
        Start a state refresh without waiting for it.

        Music Assistant polls all players one after the other, so a slow speaker must not
        hold up the others.
        """
        self._schedule_refresh()

    def _schedule_refresh(self) -> None:
        if self._refresh_task is not None and not self._refresh_task.done():
            return
        if self._transaction_lock.locked():
            return
        self._refresh_task = asyncio.get_running_loop().create_task(
            self._async_refresh_logged(), name=f"lg_musicflow_refresh_{self.host}"
        )

    async def _async_refresh_logged(self) -> None:
        try:
            await self.refresh()
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger.exception("Unexpected error refreshing LG Music Flow %s", self.host)

    async def refresh(self) -> None:
        """Poll the dynamic state, unless a playback transaction is running."""
        if self._transaction_lock.locked():
            return
        async with self._transaction_lock:
            try:
                state = await self.client.async_get_state()
            except LGMusicFlowError as err:
                self._set_unavailable(err)
                return
            topology_changed = False
            self._polls_since_topology += 1
            if self._polls_since_topology >= TOPOLOGY_REFRESH_POLLS:
                # follow groups formed or dissolved elsewhere (the LG app)
                self._polls_since_topology = 0
                try:
                    info = await self.client.async_get_product_info()
                except LGMusicFlowError as err:
                    self.logger.debug("Could not read the group of %s: %s", self.label, err)
                else:
                    topology_changed = self.apply_product_info(info)
            self.apply_state(state)
            if topology_changed:
                self._lg_provider.publish_group_state()
            # decided inside the lock: a command waiting for it runs afterwards and resumes
            if (
                self._lg_provider.pause_polling_when_idle
                and self.playback_state == PlaybackState.IDLE
                and self._current_object_id is None
            ):
                self.logger.debug("%s is idle: pausing polling until the next command", self.label)
                self._idle_suspended = True
                await self.client.async_close()

    def _set_unavailable(self, err: Exception) -> None:
        if self._unavailable_since is None:
            self._unavailable_since = time.time()
            self.logger.info("LG Music Flow %s (%s) is unavailable: %s", self.label, self.host, err)
        else:
            self.logger.debug("LG Music Flow %s still unavailable: %s", self.host, err)
        self._attr_available = False
        self.update_state()

    def apply_state(self, state: dict[str, Any]) -> None:
        """Publish a state read with LGMusicFlowClient.async_get_state."""
        if self._unavailable_since is not None:
            self.logger.info("LG Music Flow %s (%s) is available again", self.label, self.host)
            self._unavailable_since = None
        self._attr_available = True
        play = state.get("play") if isinstance(state.get("play"), dict) else {}
        func = state.get("func") if isinstance(state.get("func"), dict) else {}
        settings = state.get("settings") if isinstance(state.get("settings"), dict) else {}
        self.logger.debug("LG Music Flow %s PLAY_INFO: %s", self.host, play)
        self.logger.debug("LG Music Flow %s SETTING_INFO: %s", self.host, settings)
        self.logger.debug("LG Music Flow %s FUNC_INFO: %s", self.host, func)

        if (volume := native_to_volume(settings.get("vol"))) is not None:
            self._settings_report_volume = True
            self._attr_volume_level = volume
        if isinstance(mute := func.get("mute"), bool):
            self._attr_volume_muted = mute

        playback_state = map_playback_state(play.get("playing"))
        self._attr_playback_state = playback_state
        position = play.get("position")
        if playback_state != PlaybackState.IDLE and isinstance(position, (int, float)):
            # In Flow Mode the speaker reports the position within the continuous stream,
            # which is what Music Assistant maps onto the queue items (seconds).
            self._attr_elapsed_time = max(0.0, float(position))
            self._attr_elapsed_time_last_updated = time.time()
        elif playback_state == PlaybackState.IDLE:
            self._attr_elapsed_time = None
            self._attr_elapsed_time_last_updated = None
        self.update_state()

    # -------------------------------------------------------------------- commands

    async def play_media(self, media: PlayerMedia) -> None:
        """Prepare the H5-compatible stream and start playback (one atomic transaction)."""
        manager = self._lg_provider.stream_manager
        if manager is None:
            raise PlayerCommandFailed("LG Music Flow stream server is not running")
        # before taking this speaker's lock (both act on several speakers, this one included):
        # make sure this speaker is the LG master of the group Music Assistant expects, then
        # equalise that group's volumes if the option is on
        await self._lg_provider.async_prepare_group_for_play(self)
        await self._lg_provider.async_equalise_before_play(self)
        async with self._transaction_lock:
            self._resume_polling()
            url = await self.mass.streams.resolve_stream_url(self.protocol_id, media)
            duration = max(0, int(media.duration or 0))
            try:
                prepared = await manager.async_prepare(
                    url,
                    allowed_host=self.host,
                    content_type_hint="audio/mpeg",
                    duration=duration,
                )
            except UnsupportedStreamFormatError as err:
                raise UnplayableMediaError(str(err)) from err
            except LGMusicFlowStreamError as err:
                raise PlayerCommandFailed(f"Could not prepare the stream: {err}") from err
            self._current_object_id = prepared.object_id
            self.logger.info(
                "Playing %s object %s on %s", prepared.kind, prepared.object_id, self.label
            )
            try:
                result = await self.client.async_play_media(
                    prepared.url,
                    title=media.title or "Music Assistant",
                    artist=media.artist or "",
                    duration=duration,
                    object_id=prepared.object_id,
                )
            except LGMusicFlowError as err:
                await self._async_release_stream()
                raise PlayerCommandFailed(f"{self.label} rejected playback: {err}") from err
            if result.failed:
                await self._async_release_stream()
                raise PlayerCommandFailed(
                    f"{self.label} neither acknowledged nor started the stream "
                    f"(state {result.playback_state}, uri {result.uri!r})"
                )
            if not result.acknowledged:
                self.logger.debug(
                    "%s started without a LOCAL_PLAY_URL acknowledgement (state %s)",
                    self.host,
                    result.playback_state,
                )
            self._attr_available = True
            self._attr_current_media = media
            self._attr_playback_state = PlaybackState.PLAYING
            self._attr_elapsed_time = 0.0
            self._attr_elapsed_time_last_updated = time.time()
            self.update_state()

    async def play(self) -> None:
        """Resume playback."""
        await self._async_command(self.client.async_media_play)
        self._attr_playback_state = PlaybackState.PLAYING
        self.update_state()

    async def pause(self) -> None:
        """Pause playback."""
        await self._async_command(self.client.async_media_pause)
        self._attr_playback_state = PlaybackState.PAUSED
        self.update_state()

    async def stop(self) -> None:
        """Stop playback and release the stream object."""
        async with self._transaction_lock:
            if not self._idle_suspended:
                # an idle speaker with polling paused has nothing to stop: do not wake it
                try:
                    await self.client.async_media_stop()
                except LGMusicFlowError as err:
                    self.logger.debug("Unable to stop LG Music Flow %s: %s", self.host, err)
            await self._async_release_stream()
        self._attr_playback_state = PlaybackState.IDLE
        self._attr_current_media = None
        self._attr_elapsed_time = None
        self._attr_elapsed_time_last_updated = None
        self.update_state()

    async def volume_set(self, volume_level: int) -> None:
        """Set the volume (0..100)."""
        await self._async_command(self.client.async_set_volume, volume_to_native(volume_level))
        self._attr_volume_level = volume_level
        self.update_state()

    async def volume_mute(self, muted: bool) -> None:
        """Mute or unmute."""
        await self._async_command(self.client.async_set_mute, muted)
        self._attr_volume_muted = muted
        self.update_state()

    async def _async_command(self, command: Callable[..., Awaitable[None]], *args: Any) -> None:
        """Run one client command inside the transaction lock."""
        async with self._transaction_lock:
            self._resume_polling()
            try:
                await command(*args)
            except LGMusicFlowError as err:
                raise PlayerCommandFailed(f"{self.label}: {err}") from err

    async def _async_release_stream(self) -> None:
        object_id, self._current_object_id = self._current_object_id, None
        manager = self._lg_provider.stream_manager
        if object_id is not None and manager is not None:
            await manager.async_release(object_id)
