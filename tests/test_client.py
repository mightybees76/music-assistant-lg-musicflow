"""The speaker client against a fake asyncio speaker speaking the encrypted protocol."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import Callable
from typing import Any

import pytest

from lg_musicflow import client as client_module
from lg_musicflow.client import LGMusicFlowClient, LocalPlayResult
from lg_musicflow.exceptions import LGMusicFlowError
from lg_musicflow.protocol import HEADER_SIZE, decode_payload, encode_frame

Handler = Callable[[dict[str, Any]], list[dict[str, Any]]]


class FakeSpeaker:
    """Decodes requests and answers with the frames the handler returns."""

    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.received: list[dict[str, Any]] = []
        self.server: asyncio.AbstractServer | None = None
        self.port = 0
        self.connections = 0

    async def __aenter__(self) -> FakeSpeaker:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self.server is not None
        self.server.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            while True:
                header = await reader.readexactly(HEADER_SIZE)
                frame_type, size = struct.unpack(">BI", header)
                request = decode_payload(frame_type, await reader.readexactly(size))
                self.received.append(request)
                for response in self.handler(request):
                    writer.write(encode_frame(response))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    @property
    def commands(self) -> list[str]:
        return [request["msg"] for request in self.received]


def speaker_state(url: str | None = None, playing: int = 0) -> dict[str, Any]:
    return {"playing": playing, "position": 12, "uri": url}


def h5_handler(*, ack_local_play: bool = True, playlist_items: int = 1) -> Handler:
    """Behave like the H5 in the working trace, including events before the ack."""
    state: dict[str, Any] = {"playlist": [{"uri": "old"}] * playlist_items, "uri": None}

    def handle(request: dict[str, Any]) -> list[dict[str, Any]]:
        msg, data = request["msg"], request.get("data", {})
        if msg == "PLAYLIST_TRANS_REQ":
            items = state["playlist"]
            return [{"msg": msg, "data": {"totalsize": len(items), "playlist": items}}]
        if msg == "DELETE_PLAYLIST":
            state["playlist"] = []
            return [{"msg": msg, "result": "OK"}]
        if msg == "ADD_PLAYLIST":
            state["playlist"] = list(data["item"])
            return [{"msg": msg, "result": "OK"}]
        if msg == "LOCAL_PLAY_URL":
            state["uri"] = data["item"]["uri"]
            events = [
                {"msg": "PLAY_INFO", "data": {"playing": 4}},
                {"msg": "PLAY_INFO", "data": {"playing": 0}},
            ]
            return events + ([{"msg": msg, "result": "OK"}] if ack_local_play else [])
        if msg == "PLAY_INFO_REQ":
            return [{"msg": msg, "data": speaker_state(state["uri"], 0)}]
        if msg == "FUNC_INFO_REQ":
            return [{"msg": msg, "data": {"type": 0, "mute": False}}]
        if msg == "SETTING_INFO_REQ":
            return [{"msg": msg, "data": {"vol": 53}}]
        if msg == "PRODUCT_INFO":
            return [{"msg": msg, "data": {"modelname": "NP8540", "info": {"wirelessmac": "x"}}}]
        return [{"msg": msg, "result": "OK"}]

    return handle


async def test_play_transaction_order_and_intermediate_events() -> None:
    async with FakeSpeaker(h5_handler()) as speaker:
        client = LGMusicFlowClient("127.0.0.1", speaker.port)
        result = await client.async_play_media(
            "http://ma/audio-item-1", object_id="77", duration=180
        )
        await client.async_close()
    assert speaker.commands == [
        "PLAY_TIME_SET",
        "PLAYLIST_TRANS_REQ",
        "DELETE_PLAYLIST",
        "PLAYLIST_TRANS_REQ",
        "ADD_PLAYLIST",
        "PLAYLIST_TRANS_REQ",
        "LOCAL_PLAY_URL",
        "PLAY_INFO_REQ",
    ]
    added = speaker.received[4]["data"]["item"][0]
    local_play = speaker.received[6]["data"]["item"]
    # HTTP object id == LG playlist objID
    assert added["objID"] == local_play["objID"] == "77"
    assert added["duration"] == 180 and local_play["duration"] == 0
    # the intermediate PLAY_INFO events were not taken as the acknowledgement
    assert result.acknowledged
    assert result.observed_states == (4, 0)
    assert result.retained and result.playing and not result.failed


async def test_empty_playlist_skips_delete() -> None:
    async with FakeSpeaker(h5_handler(playlist_items=0)) as speaker:
        client = LGMusicFlowClient("127.0.0.1", speaker.port)
        await client.async_play_media("http://ma/audio-item-1", object_id="1")
        await client.async_close()
    assert "DELETE_PLAYLIST" not in speaker.commands


async def test_late_acknowledgement_is_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module, "PLAYBACK_START_TIMEOUT", 0.3)
    async with FakeSpeaker(h5_handler(ack_local_play=False)) as speaker:
        client = LGMusicFlowClient("127.0.0.1", speaker.port, timeout=0.3)
        result = await client.async_play_media("http://ma/audio-item-2", object_id="2")
        await client.async_close()
    assert not result.acknowledged
    assert result.retained
    assert not result.failed
    # the timed-out connection was dropped and the verification reconnected
    assert speaker.connections == 2


async def test_explicit_rejection_raises() -> None:
    h5 = h5_handler()

    def handler(request: dict[str, Any]) -> list[dict[str, Any]]:
        if request["msg"] == "LOCAL_PLAY_URL":
            return [{"msg": "LOCAL_PLAY_URL", "result": "FAIL"}]
        return h5(request)

    async with FakeSpeaker(handler) as speaker:
        client = LGMusicFlowClient("127.0.0.1", speaker.port)
        with pytest.raises(LGMusicFlowError, match="rejected LOCAL_PLAY_URL"):
            await client.async_play_media("http://ma/audio-item-3", object_id="3")
        await client.async_close()


async def test_not_retained_raises() -> None:
    h5 = h5_handler()

    def handler(request: dict[str, Any]) -> list[dict[str, Any]]:
        if request["msg"] == "PLAYLIST_TRANS_REQ":
            return [{"msg": "PLAYLIST_TRANS_REQ", "data": {"totalsize": 0, "playlist": []}}]
        return h5(request)

    async with FakeSpeaker(handler) as speaker:
        client = LGMusicFlowClient("127.0.0.1", speaker.port)
        with pytest.raises(LGMusicFlowError, match="did not retain"):
            await client.async_play_media("http://ma/audio-item-4", object_id="4")
        await client.async_close()


async def test_get_state_reads_the_dynamic_endpoints_only() -> None:
    async with FakeSpeaker(h5_handler()) as speaker:
        client = LGMusicFlowClient("127.0.0.1", speaker.port)
        state = await client.async_get_state()
        await client.async_close()
    assert speaker.commands == ["PLAY_INFO_REQ", "FUNC_INFO_REQ", "SETTING_INFO_REQ"]
    assert state["settings"]["vol"] == 53
    assert state["func"]["mute"] is False


async def test_persistent_connection_is_reused() -> None:
    async with FakeSpeaker(h5_handler()) as speaker:
        client = LGMusicFlowClient("127.0.0.1", speaker.port)
        await client.async_get_state()
        await client.async_set_volume(54)
        await client.async_close()
    assert speaker.connections == 1
    assert speaker.received[-1] == {"msg": "VOLUME_SETTING", "data": {"vol": 54, "fadetime": 0}}


async def test_unreachable_speaker() -> None:
    server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    client = LGMusicFlowClient("127.0.0.1", port, timeout=0.5)
    with pytest.raises(LGMusicFlowError):
        await client.async_get_state()


@pytest.mark.parametrize(
    ("result", "failed"),
    [
        (LocalPlayResult(True, False, None, None), False),
        (LocalPlayResult(False, True, 4, "u"), False),
        (LocalPlayResult(False, False, 4, None), False),
        (LocalPlayResult(False, False, 3, None, observed_states=(4,)), False),
        (LocalPlayResult(False, False, 3, None), True),
        (LocalPlayResult(False, False, None, None), True),
        (LocalPlayResult(False, False, 0, "http://other"), True),
    ],
)
def test_play_result_failure_rules(result: LocalPlayResult, failed: bool) -> None:
    assert result.failed is failed
