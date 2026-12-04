"""Async client for communicating with LG Music Flow speakers on TCP port 9741."""

# Adapted from sidprax/ha-lg-musicflow (MIT); see THIRD_PARTY_NOTICES.md.
#
# Changes from the upstream Home Assistant client:
# - framework-neutral exceptions (exceptions.py);
# - async_play_media returns a LocalPlayResult and tolerates a LOCAL_PLAY_URL
#   acknowledgement that does not arrive before the timeout, verifying the outcome
#   with PLAY_INFO_REQ instead;
# - async_get_state polls only the dynamic endpoints the provider publishes;
# - a cancelled command drops the connection so no stale response is read later;
# - GROUP_SET / GROUP_DESTROY for native grouping (from a capture of the LG app).
# The command sequence, payloads and response matching are unchanged.

from __future__ import annotations

import asyncio
import logging
import struct
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .constants import (
    COMMAND_TIMEOUT,
    DEFAULT_PORT,
    PLAY_CTRL_PAUSE,
    PLAY_CTRL_PLAY,
    PLAY_CTRL_STOP,
    PLAYBACK_START_TIMEOUT,
    STATE_BUFFERING,
    STATE_PLAYING,
)
from .exceptions import LGMusicFlowError
from .protocol import HEADER_SIZE, decode_payload, encode_frame

_LOGGER = logging.getLogger(__name__)

# The PRODUCT_INFO request exactly as the working integration sends it. The day/hour/min
# fields look like the controller app's clock, but it is not known whether the speaker
# applies them, so the proven payload is kept unchanged and is only sent while reading a
# speaker's identity (never from the regular poll).
PRODUCT_INFO_REQUEST: dict[str, Any] = {
    "day": 6,
    "hour": 4,
    "id": "and0000000000000000",
    "min": 34,
    "option": 0,
}

MAX_FRAME_BYTES = 8 * 1024 * 1024


@dataclass(slots=True, frozen=True)
class LocalPlayResult:
    """Observed outcome of the LOCAL_PLAY_URL playback transaction."""

    acknowledged: bool
    retained: bool
    playback_state: int | None
    uri: str | None
    play_info: dict[str, Any] = field(default_factory=dict)
    observed_states: tuple[int, ...] = ()

    @property
    def playing(self) -> bool:
        """Return whether the speaker reported that it is playing."""
        return self.playback_state == STATE_PLAYING

    @property
    def buffering(self) -> bool:
        """Return whether the speaker reported that it is buffering."""
        return self.playback_state == STATE_BUFFERING

    @property
    def failed(self) -> bool:
        """
        Return whether playback must be considered failed.

        A late acknowledgement is not a failure when the speaker retained the URL or
        moved to buffering/playing (it is not confirmed that every firmware echoes the
        URI in PLAY_INFO, so the state counts as evidence too). An explicit rejection
        never reaches this point: the client raises instead.
        """
        if self.acknowledged or self.retained:
            return False
        if self.uri:
            # the speaker reports a URI, and it is not the one requested
            return True
        active = (STATE_PLAYING, STATE_BUFFERING)
        return self.playback_state not in active and not any(
            state in active for state in self.observed_states
        )


class LGMusicFlowClient:
    """Asynchronous client for an LG Music Flow soundbar/speaker."""

    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        timeout: float = COMMAND_TIMEOUT,
        *,
        encrypted: bool = True,
    ) -> None:
        """Initialize the client."""
        self.host = host
        self.port = port
        self.timeout = timeout
        self.encrypted = encrypted
        self._lock = asyncio.Lock()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._broadcasts: deque[dict[str, Any]] = deque(maxlen=100)
        self._next_object_id = 1

    @property
    def connected(self) -> bool:
        """Return whether the persistent control socket is open."""
        return self._writer is not None and not self._writer.is_closing()

    async def _async_connect_locked(self) -> None:
        """Open the persistent control socket while holding the command lock."""
        if self.connected:
            return
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port),
                timeout=self.timeout,
            )
        except (TimeoutError, OSError) as err:
            self._reader = None
            self._writer = None
            raise LGMusicFlowError(f"Connection to {self.host}:{self.port} failed: {err}") from err

    async def _async_close_locked(self) -> None:
        """Close the persistent control socket while holding the command lock."""
        writer = self._writer
        self._reader = None
        self._writer = None
        if writer is None:
            return
        writer.close()
        try:
            await writer.wait_closed()
        except (ConnectionError, OSError):
            pass

    async def async_close(self) -> None:
        """Close the persistent speaker connection."""
        async with self._lock:
            await self._async_close_locked()

    def drain_broadcasts(self) -> list[dict[str, Any]]:
        """Return and clear unsolicited messages received between responses."""
        broadcasts = list(self._broadcasts)
        self._broadcasts.clear()
        return broadcasts

    async def _async_read_frame(self, deadline: float) -> dict[str, Any]:
        """Read and decode one frame before the absolute deadline."""
        if self._reader is None:
            raise LGMusicFlowError("Speaker connection is not open")
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError
        header = await asyncio.wait_for(self._reader.readexactly(HEADER_SIZE), timeout=remaining)
        frame_type, size = struct.unpack(">BI", header)
        if size <= 0 or size > MAX_FRAME_BYTES:
            raise LGMusicFlowError(f"Invalid speaker frame length: {size}")
        remaining = deadline - asyncio.get_running_loop().time()
        body = await asyncio.wait_for(self._reader.readexactly(size), timeout=max(remaining, 0.001))
        return decode_payload(frame_type, body)

    async def async_send_command(
        self,
        msg_type: str,
        data: dict[str, Any] | None = None,
        *,
        expected_msg: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send one request and wait for its matching response."""
        payload: dict[str, Any] = {"msg": msg_type}
        if data is not None:
            payload["data"] = data
        packet = encode_frame(payload, encrypted=self.encrypted)
        expected = expected_msg or msg_type

        async with self._lock:
            try:
                await self._async_connect_locked()
                if self._writer is None:
                    raise LGMusicFlowError("Speaker connection is not open")
                self._writer.write(packet)
                await self._writer.drain()

                response_timeout = self.timeout if timeout is None else timeout
                deadline = asyncio.get_running_loop().time() + response_timeout
                while True:
                    response = await self._async_read_frame(deadline)
                    response_type = response.get("msg")
                    if response_type == "MSG_PARSING_ERROR":
                        raise LGMusicFlowError(f"Speaker rejected {msg_type}: malformed request")
                    if response_type == expected:
                        result = response.get("result")
                        if result not in (None, "OK", 0, "0"):
                            raise LGMusicFlowError(f"Speaker rejected {msg_type}: {result}")
                        return response
                    # Unsolicited events (for example PLAY_INFO while buffering) are kept;
                    # they are never mistaken for the response to this command.
                    self._broadcasts.append(response)
            except LGMusicFlowError:
                await self._async_close_locked()
                raise
            except asyncio.CancelledError:
                # A cancelled command leaves an unread response on the socket; drop the
                # connection so the next command cannot read a stale frame.
                await self._async_close_locked()
                raise
            except (
                asyncio.IncompleteReadError,
                TimeoutError,
                ConnectionError,
                OSError,
                ValueError,
            ) as err:
                await self._async_close_locked()
                raise LGMusicFlowError(
                    f"Error communicating with {self.host}:{self.port}: {err}"
                ) from err

    async def async_get_product_info(self) -> dict[str, Any]:
        """Fetch general product information (name, model, MAC, supported functions)."""
        res = await self.async_send_command("PRODUCT_INFO", dict(PRODUCT_INFO_REQUEST))
        data = res.get("data", {})
        return data if isinstance(data, dict) else {}

    async def async_get_status(self) -> dict[str, Any]:
        """Fetch the full live state (functions, play info, EQ, settings)."""
        func_res = await self.async_send_command("FUNC_INFO_REQ")
        play_res = await self.async_send_command("PLAY_INFO_REQ")
        eq_res = await self.async_send_command("EQ_INFO_REQ")
        settings_res = await self.async_send_command("SETTING_INFO_REQ")
        return {
            "func": func_res.get("data", {}),
            "play": play_res.get("data", {}),
            "eq": eq_res.get("data", {}),
            "settings": settings_res.get("data", {}),
        }

    async def async_get_state(self) -> dict[str, Any]:
        """
        Fetch only the dynamic state the provider publishes.

        PLAY_INFO_REQ carries the playback state and position, FUNC_INFO_REQ the mute
        state and SETTING_INFO_REQ the volume: the sources the working integration reads.
        """
        play_res = await self.async_send_command("PLAY_INFO_REQ")
        func_res = await self.async_send_command("FUNC_INFO_REQ")
        settings_res = await self.async_send_command("SETTING_INFO_REQ")
        return {
            "func": func_res.get("data", {}),
            "play": play_res.get("data", {}),
            "settings": settings_res.get("data", {}),
        }

    async def async_set_volume(self, volume: int) -> None:
        """Set the native volume level."""
        await self.async_send_command("VOLUME_SETTING", {"vol": volume, "fadetime": 0})

    async def async_set_mute(self, mute: bool) -> None:
        """Set mute state."""
        await self.async_send_command("MUTE_SET", {"mute": mute})

    async def async_set_function(self, func_code: int) -> None:
        """Set source/function mode (0=Wi-Fi, 4=Optical, 6=HDMI, 1=Bluetooth, etc.)."""
        await self.async_send_command("FUNCTION_SET", {"type": func_code})

    async def async_set_sound_mode(self, eq_code: int) -> None:
        """Set sound mode / equalizer preset."""
        await self.async_send_command("EQ_SETTING", {"type": 0, "value": eq_code})
        await self.async_send_command("EQ_SETTING", {"type": 4, "value": 1})

    async def async_group_set(self, grinfo: str) -> None:
        """Send a group definition (see grouping.build_grinfo)."""
        await self.async_send_command("GROUP_SET", {"grinfo": grinfo, "isAllWired": False})

    async def async_group_destroy(self) -> None:
        """Leave or dissolve the speaker's group."""
        await self.async_send_command("GROUP_DESTROY")

    async def async_power_off(self) -> None:
        """Send power off command to put the speaker in standby."""
        await self.async_send_command("POWER_OFF")

    async def async_play_media(
        self,
        url: str,
        title: str = "Music Assistant",
        artist: str = "",
        *,
        duration: int = 0,
        object_id: str | None = None,
    ) -> LocalPlayResult:
        """Load one media item and begin playback using the controller playback sequence."""
        if object_id is None:
            object_id = str(self._next_object_id)
            self._next_object_id += 1

        self.drain_broadcasts()
        await self.async_send_command("PLAY_TIME_SET", {"set": True})

        playlist = await self.async_send_command(
            "PLAYLIST_TRANS_REQ",
            {"all": False, "startidx": 0},
        )
        playlist_data = playlist.get("data", {})
        if playlist_data.get("totalsize", 0):
            await self.async_send_command(
                "DELETE_PLAYLIST",
                {"curIdx": 0, "idx": 0, "type": 2},
            )
            await self.async_send_command(
                "PLAYLIST_TRANS_REQ",
                {"all": False, "startidx": 0},
            )

        playlist_item = {
            "accessToken": "",
            "actionId": "",
            "albumart": "",
            "albumtitle": "",
            "artist": artist,
            "clientType": "",
            "cobrandId": "",
            "contentsType": "",
            "cptype": 0,
            "duration": max(0, int(duration)),
            "exception": "",
            "idx": 0,
            "inactive": False,
            "logon": "",
            "objID": object_id,
            "password": "",
            "playConfirm": False,
            "playing": 0,
            "position": 0,
            "refreshToken": "",
            "repeat": 0,
            "shuffle": False,
            "source": 0,
            "title": title,
            "trackId": "",
            "uri": url,
        }
        await self.async_send_command(
            "ADD_PLAYLIST",
            {
                "cursize": 0,
                "item": [playlist_item],
                "position": 0,
                "startidx": 0,
                "totalsize": 1,
            },
        )
        confirmed = await self.async_send_command(
            "PLAYLIST_TRANS_REQ",
            {"all": False, "startidx": 0},
        )
        confirmed_items = confirmed.get("data", {}).get("playlist", [])
        if not confirmed_items or confirmed_items[0].get("uri") != url:
            raise LGMusicFlowError("Speaker did not retain the queued media item")

        local_item = {**playlist_item, "duration": 0}
        play_req = {
            "add": False,
            "item": local_item,
            "position": 0,
            "sync": False,
            "time": 0,
        }
        acknowledged = True
        try:
            # Intermediate PLAY_INFO events (buffering, then playing) may arrive before
            # the real LOCAL_PLAY_URL response; async_send_command keeps waiting for it.
            await self.async_send_command(
                "LOCAL_PLAY_URL",
                play_req,
                timeout=max(self.timeout, PLAYBACK_START_TIMEOUT),
            )
        except LGMusicFlowError as err:
            if not isinstance(err.__cause__, TimeoutError):
                raise
            # Some H5 units start the URL without acknowledging LOCAL_PLAY_URL in time.
            acknowledged = False
            _LOGGER.debug("%s did not acknowledge LOCAL_PLAY_URL in time", self.host)

        observed = tuple(
            event["data"]["playing"]
            for event in self.drain_broadcasts()
            if event.get("msg") == "PLAY_INFO"
            and isinstance(event.get("data"), dict)
            and isinstance(event["data"].get("playing"), int)
        )
        # After a timeout the connection was closed; this query reconnects and tells a
        # retained/playing/buffering URL apart from a real failure.
        play_info = (await self.async_send_command("PLAY_INFO_REQ")).get("data", {})
        retained_uri = play_info.get("uri")
        state = play_info.get("playing")
        return LocalPlayResult(
            acknowledged=acknowledged,
            retained=retained_uri == url,
            playback_state=state if isinstance(state, int) else None,
            uri=retained_uri,
            play_info=play_info,
            observed_states=observed,
        )

    async def _async_play_ctrl(self, code: int) -> None:
        await self.async_send_command("PLAY_CMD", {"playctrl": code, "repeat": 0, "shuffle": False})

    async def async_media_play(self) -> None:
        """Resume playback."""
        await self._async_play_ctrl(PLAY_CTRL_PLAY)

    async def async_media_pause(self) -> None:
        """Pause playback."""
        await self._async_play_ctrl(PLAY_CTRL_PAUSE)

    async def async_media_stop(self) -> None:
        """Stop playback."""
        await self._async_play_ctrl(PLAY_CTRL_STOP)
