"""Async client for LG Music Flow speakers on TCP port 9741."""
from __future__ import annotations
import asyncio, struct
from collections import deque
from dataclasses import dataclass
from typing import Any
from .constants import DEFAULT_PORT, PLAY_CTRL_PAUSE, PLAY_CTRL_PLAY, PLAY_CTRL_STOP
from .exceptions import LGMusicFlowError
from .protocol import HEADER_SIZE, decode_payload, encode_frame
_PLAYBACK_START_TIMEOUT = 15.0

@dataclass(slots=True, frozen=True)
class LocalPlayResult:
    """Observed outcome after LOCAL_PLAY_URL, including timeout verification."""
    acknowledged: bool
    retained: bool
    playback_state: int | None
    uri: str | None
    play_info: dict[str, Any]

    @property
    def playing(self) -> bool:
        return self.playback_state == 0

    @property
    def buffering(self) -> bool:
        return self.playback_state == 4

class LGMusicFlowClient:
    def __init__(self, host: str, port: int = DEFAULT_PORT, timeout: float = 4.0, *, encrypted: bool = True) -> None:
        self.host, self.port, self.timeout, self.encrypted = host, port, timeout, encrypted
        self._lock = asyncio.Lock(); self._reader = None; self._writer = None
        self._broadcasts: deque[dict[str, Any]] = deque(maxlen=100); self._next_object_id = 1
    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()
    async def _async_connect_locked(self) -> None:
        if self.connected: return
        try: self._reader, self._writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout)
        except (asyncio.TimeoutError, OSError) as err:
            self._reader = self._writer = None
            raise LGMusicFlowError(f"Connection to {self.host}:{self.port} failed: {err}") from err
    async def _async_close_locked(self) -> None:
        writer = self._writer; self._reader = self._writer = None
        if writer is None: return
        writer.close()
        try: await writer.wait_closed()
        except (ConnectionError, OSError): pass
    async def async_close(self) -> None:
        async with self._lock: await self._async_close_locked()
    async def __aenter__(self): await self._async_connect_for_context(); return self
    async def __aexit__(self, exc_type, exc, tb): await self.async_close()
    async def _async_connect_for_context(self):
        async with self._lock: await self._async_connect_locked()
    def drain_broadcasts(self) -> list[dict[str, Any]]:
        items = list(self._broadcasts); self._broadcasts.clear(); return items
    async def _async_read_frame(self, deadline: float) -> dict[str, Any]:
        if self._reader is None: raise LGMusicFlowError("Speaker connection is not open")
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0: raise asyncio.TimeoutError
        header = await asyncio.wait_for(self._reader.readexactly(HEADER_SIZE), remaining)
        frame_type, size = struct.unpack(">BI", header)
        if size <= 0 or size > 8 * 1024 * 1024: raise LGMusicFlowError(f"Invalid speaker frame length: {size}")
        body = await asyncio.wait_for(self._reader.readexactly(size), max(deadline - asyncio.get_running_loop().time(), .001))
        return decode_payload(frame_type, body)
    async def async_send_command(self, msg_type: str, data: dict[str, Any] | None = None, *, expected_msg: str | None = None, timeout: float | None = None) -> dict[str, Any]:
        payload = {"msg": msg_type}
        if data is not None: payload["data"] = data
        packet, expected = encode_frame(payload, encrypted=self.encrypted), expected_msg or msg_type
        async with self._lock:
            try:
                await self._async_connect_locked()
                if self._writer is None: raise LGMusicFlowError("Speaker connection is not open")
                self._writer.write(packet); await self._writer.drain()
                deadline = asyncio.get_running_loop().time() + (self.timeout if timeout is None else timeout)
                while True:
                    response = await self._async_read_frame(deadline); response_type = response.get("msg")
                    if response_type == "MSG_PARSING_ERROR": raise LGMusicFlowError(f"Speaker rejected {msg_type}: malformed request")
                    if response_type == expected:
                        result = response.get("result")
                        if result not in (None, "OK", 0, "0"): raise LGMusicFlowError(f"Speaker rejected {msg_type}: {result}")
                        return response
                    self._broadcasts.append(response)
            except LGMusicFlowError:
                await self._async_close_locked(); raise
            except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, OSError, ValueError) as err:
                await self._async_close_locked(); raise LGMusicFlowError(f"Error communicating with {self.host}:{self.port}: {err}") from err
    async def async_get_product_info(self):
        return (await self.async_send_command("PRODUCT_INFO", {"day":6,"hour":4,"id":"and0000000000000000","min":34,"option":0})).get("data", {})
    async def async_get_status(self):
        f = await self.async_send_command("FUNC_INFO_REQ"); p = await self.async_send_command("PLAY_INFO_REQ"); e = await self.async_send_command("EQ_INFO_REQ"); s = await self.async_send_command("SETTING_INFO_REQ")
        return {"func":f.get("data",{}),"play":p.get("data",{}),"eq":e.get("data",{}),"settings":s.get("data",{})}
    async def async_set_volume(self, volume:int): await self.async_send_command("VOLUME_SETTING", {"vol":volume,"fadetime":0})
    async def async_set_mute(self, mute:bool): await self.async_send_command("MUTE_SET", {"mute":mute})
    async def async_set_function(self, code:int): await self.async_send_command("FUNCTION_SET", {"type":code})
    async def async_set_sound_mode(self, code:int):
        await self.async_send_command("EQ_SETTING", {"type":0,"value":code}); await self.async_send_command("EQ_SETTING", {"type":4,"value":1})
    async def async_power_off(self): await self.async_send_command("POWER_OFF")
    async def async_play_media(self, url:str, title:str="Music Assistant", artist:str="", *, duration:int=0, object_id:str|None=None) -> LocalPlayResult:
        if object_id is None: object_id=str(self._next_object_id); self._next_object_id += 1
        await self.async_send_command("PLAY_TIME_SET", {"set":True})
        playlist = await self.async_send_command("PLAYLIST_TRANS_REQ", {"all":False,"startidx":0})
        if playlist.get("data",{}).get("totalsize",0):
            await self.async_send_command("DELETE_PLAYLIST", {"curIdx":0,"idx":0,"type":2})
            await self.async_send_command("PLAYLIST_TRANS_REQ", {"all":False,"startidx":0})
        item={"accessToken":"","actionId":"","albumart":"","albumtitle":"","artist":artist,"clientType":"","cobrandId":"","contentsType":"","cptype":0,"duration":max(0,int(duration)),"exception":"","idx":0,"inactive":False,"logon":"","objID":object_id,"password":"","playConfirm":False,"playing":0,"position":0,"refreshToken":"","repeat":0,"shuffle":False,"source":0,"title":title,"trackId":"","uri":url}
        await self.async_send_command("ADD_PLAYLIST", {"cursize":0,"item":[item],"position":0,"startidx":0,"totalsize":1})
        confirmed = await self.async_send_command("PLAYLIST_TRANS_REQ", {"all":False,"startidx":0})
        items = confirmed.get("data",{}).get("playlist",[])
        if not items or items[0].get("uri") != url: raise LGMusicFlowError("Speaker did not retain the queued media item")
        acknowledged = True
        try:
            await self.async_send_command("LOCAL_PLAY_URL", {"add":False,"item":{**item,"duration":0},"position":0,"sync":False,"time":0}, timeout=max(self.timeout,_PLAYBACK_START_TIMEOUT))
        except LGMusicFlowError as err:
            # H5 units may retain/start the URL without acknowledging LOCAL_PLAY_URL.
            if not isinstance(err.__cause__, asyncio.TimeoutError):
                raise
            acknowledged = False
        # The command connection is closed on timeout; this query reconnects and
        # distinguishes retained/playing/buffering/idle from a true command failure.
        play_info = (await self.async_send_command("PLAY_INFO_REQ")).get("data", {})
        retained_uri = play_info.get("uri")
        return LocalPlayResult(
            acknowledged=acknowledged,
            retained=retained_uri == url,
            playback_state=play_info.get("playing"),
            uri=retained_uri,
            play_info=play_info,
        )
    async def _play_ctrl(self, code:int): await self.async_send_command("PLAY_CMD", {"playctrl":code,"repeat":0,"shuffle":False})
    async def async_media_play(self): await self._play_ctrl(PLAY_CTRL_PLAY)
    async def async_media_pause(self): await self._play_ctrl(PLAY_CTRL_PAUSE)
    async def async_media_stop(self): await self._play_ctrl(PLAY_CTRL_STOP)
