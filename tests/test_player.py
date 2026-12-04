"""The native PlayerProtocol: identity, state mapping, playback and atomic transactions."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest
from fakes import FakeStreamManager, RecordingClient, make_provider
from music_assistant_models.enums import (
    ContentType,
    IdentifierType,
    PlaybackState,
    PlayerFeature,
)
from music_assistant_models.errors import PlayerCommandFailed, UnplayableMediaError
from music_assistant_models.player import PlayerMedia

from lg_musicflow.client import LocalPlayResult
from lg_musicflow.exceptions import LGMusicFlowError
from lg_musicflow.identity import parse_identity
from lg_musicflow.player import (
    LGMusicFlowProtocol,
    build_device_info,
    map_playback_state,
    native_to_volume,
    volume_to_native,
)
from music_assistant.constants import PlaybackMethod, PlaybackQuality

IDENTITY = parse_identity(
    "192.168.1.20",
    {"modelname": "NP8540", "petname": "Speaker A", "info": {"wirelessmac": "aa:bb:cc:00:00:01"}},
)
assert IDENTITY is not None


def make_protocol(client: RecordingClient | None = None) -> tuple[LGMusicFlowProtocol, Any]:
    provider = make_provider()
    provider.stream_manager = FakeStreamManager()
    protocol = LGMusicFlowProtocol(
        provider,
        IDENTITY,
        client or RecordingClient(),  # type: ignore[arg-type]
    )
    return protocol, provider


def media(title: str = "Track 1") -> PlayerMedia:
    return PlayerMedia(uri="library://track/1", title=title, artist="Artist", duration=181.4)


@pytest.mark.parametrize(
    ("code", "state"),
    [
        (0, PlaybackState.PLAYING),
        (4, PlaybackState.PLAYING),  # buffering is not the end of playback
        (1, PlaybackState.PAUSED),
        (2, PlaybackState.IDLE),
        (3, PlaybackState.IDLE),
        (None, PlaybackState.IDLE),
        ("x", PlaybackState.IDLE),
    ],
)
def test_map_playback_state(code: object, state: PlaybackState) -> None:
    assert map_playback_state(code) == state


def test_volume_conversion() -> None:
    assert native_to_volume(53) == 53
    assert native_to_volume("54") == 54
    assert native_to_volume(150) == 100
    assert native_to_volume(True) is None
    assert native_to_volume(None) is None
    assert volume_to_native(0) == 0
    assert volume_to_native(100) == 100


def test_device_info_identifiers() -> None:
    device_info = build_device_info(IDENTITY)
    assert device_info.identifiers[IdentifierType.MAC_ADDRESS] == "AA:BB:CC:00:00:01"
    assert device_info.identifiers[IdentifierType.IP_ADDRESS] == "192.168.1.20"
    assert device_info.manufacturer == "LG Electronics"
    assert device_info.model == "NP8540"


def test_protocol_identity_and_capabilities() -> None:
    protocol, _ = make_protocol()
    assert protocol.protocol_id == "lg_musicflow_aabbcc000001"
    assert protocol.name == "Speaker A"
    assert protocol.playback_methods == {PlaybackMethod.CONTINUOUS}
    assert protocol.playback_quality_codecs == {PlaybackQuality.COMPRESSED: ContentType.MP3}
    assert protocol.live_source_codecs == {PlaybackQuality.COMPRESSED: ContentType.MP3}
    assert protocol.needs_poll


def test_pause_stops_instead() -> None:
    """The H5 drops its connection on pause and can not resume the stream at that offset."""
    protocol, _ = make_protocol()
    assert protocol.stops_on_pause is True
    # pause stays a supported command; Music Assistant turns it into a stop
    assert PlayerFeature.PAUSE in protocol.supported_features


def test_label_uses_the_player_name_once_attached() -> None:
    from fakes import FakePlayer

    protocol, _ = make_protocol()
    assert protocol.label == "Speaker A"  # the speaker's own name
    protocol.set_player(FakePlayer(protocol))
    assert protocol.label == "Speaker A in MA"  # the Music Assistant player name


def test_no_deprecated_requires_flow_mode() -> None:
    assert "requires_flow_mode" not in LGMusicFlowProtocol.__dict__


def test_subclassing_logs_no_deprecation(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)

    class Probe(LGMusicFlowProtocol):
        pass

    assert "requires_flow_mode" not in caplog.text


async def test_on_attach_takes_the_player_and_refreshes() -> None:
    client = RecordingClient()
    protocol, _ = make_protocol(client)
    await protocol.on_attach(SimpleNamespace(player_id="x"))
    assert protocol._refresh_task is not None
    await protocol._refresh_task
    assert ("start", "state") in client.events
    await protocol.on_detach()
    assert client.closed


def test_apply_state() -> None:
    protocol, provider = make_protocol()
    protocol.apply_state(
        {
            "play": {"playing": 4, "position": 37},
            "func": {"mute": True},
            "settings": {"vol": 54},
        }
    )
    assert protocol.playback_state == PlaybackState.PLAYING
    assert protocol.elapsed_time == 37.0
    assert protocol.elapsed_time_last_updated is not None
    assert protocol.volume_level == 54
    assert protocol.volume_muted is True
    assert protocol.available
    assert provider.mass.players.unattached_updates == 1

    protocol.apply_state({"play": {"playing": 3}, "func": {}, "settings": {}})
    assert protocol.playback_state == PlaybackState.IDLE
    assert protocol.elapsed_time is None
    assert protocol.volume_level == 54  # unchanged when not reported


async def test_unavailable_then_available() -> None:
    class Failing(RecordingClient):
        async def async_get_state(self) -> dict[str, Any]:
            raise LGMusicFlowError("timed out")

    protocol, _ = make_protocol(Failing())
    await protocol.refresh()
    assert not protocol.available
    assert protocol.poll_interval == 30
    protocol.apply_state({"play": {"playing": 3}})
    assert protocol.available
    assert protocol.poll_interval == 5


async def test_play_media_success() -> None:
    client = RecordingClient()
    protocol, provider = make_protocol(client)
    item = media()
    await protocol.play_media(item)
    assert provider.stream_manager.prepared == ["1"]
    assert protocol.current_object_id == "1"
    assert protocol.playback_state == PlaybackState.PLAYING
    assert protocol.current_media is item
    assert protocol.elapsed_time == 0.0


async def test_play_media_uses_the_resolved_stream_url() -> None:
    seen: list[str] = []

    class Client(RecordingClient):
        async def async_play_media(self, url: str, **kwargs: Any) -> Any:
            seen.append(kwargs["object_id"])
            return await super().async_play_media(url, **kwargs)

    protocol, provider = make_protocol(Client())
    calls: list[tuple[str, Any]] = []

    async def resolve(player_id: str, item: Any, queue_index: Any = None) -> str:
        calls.append((player_id, item))
        return "http://192.168.1.10:8097/flow/s/q/i/p.mp3"

    provider.mass.streams.resolve_stream_url = resolve
    item = media()
    await protocol.play_media(item)
    assert calls == [("lg_musicflow_aabbcc000001", item)]
    assert seen == ["1"]  # HTTP object id is the playlist objID


async def test_play_media_failure_releases_and_raises() -> None:
    client = RecordingClient()
    client.play_result = LocalPlayResult(False, False, 3, None)
    protocol, provider = make_protocol(client)
    with pytest.raises(PlayerCommandFailed):
        await protocol.play_media(media())
    assert provider.stream_manager.released == ["1"]
    assert protocol.current_object_id is None


async def test_play_media_rejection_releases_and_raises() -> None:
    client = RecordingClient()
    client.play_error = LGMusicFlowError("Speaker rejected LOCAL_PLAY_URL: FAIL")
    protocol, provider = make_protocol(client)
    with pytest.raises(PlayerCommandFailed):
        await protocol.play_media(media())
    assert provider.stream_manager.released == ["1"]


async def test_late_ack_with_buffering_is_success() -> None:
    client = RecordingClient()
    client.play_result = LocalPlayResult(False, False, 4, None)
    protocol, _ = make_protocol(client)
    await protocol.play_media(media())
    assert protocol.playback_state == PlaybackState.PLAYING


async def test_non_mp3_flow_is_unplayable() -> None:
    protocol, provider = make_protocol()
    provider.mass.streams.url = "http://192.168.1.10:8097/flow/s/q/i/p.flac"
    with pytest.raises(UnplayableMediaError):
        await protocol.play_media(media())


async def test_spotify_connect_plays_as_a_live_stream() -> None:
    protocol, provider = make_protocol()
    provider.mass.streams.url = "http://192.168.1.10:8097/source/s/spotify/p.mp3"
    await protocol.play_media(media())
    assert provider.stream_manager.prepared == ["1"]
    assert protocol.playback_state == PlaybackState.PLAYING


async def test_universal_group_member_plays_the_group_stream() -> None:
    protocol, provider = make_protocol()
    provider.mass.streams.url = "http://192.168.1.10:8097/ugp/ugp_g1.mp3?player_id=pl1"
    await protocol.play_media(media())
    assert provider.stream_manager.prepared == ["1"]
    assert protocol.playback_state == PlaybackState.PLAYING


async def test_stop_releases_the_stream_object() -> None:
    client = RecordingClient()
    protocol, provider = make_protocol(client)
    await protocol.play_media(media())
    await protocol.stop()
    assert provider.stream_manager.released == ["1"]
    assert protocol.playback_state == PlaybackState.IDLE
    assert protocol.current_media is None


async def test_volume_and_mute() -> None:
    client = RecordingClient()
    protocol, _ = make_protocol(client)
    await protocol.volume_set(54)
    await protocol.volume_mute(True)
    assert protocol.volume_level == 54
    assert protocol.volume_muted is True
    assert client.state["settings"]["vol"] == 54


async def test_command_errors_become_player_command_failed() -> None:
    class Failing(RecordingClient):
        async def async_media_pause(self) -> None:
            raise LGMusicFlowError("no route")

    protocol, _ = make_protocol(Failing())
    with pytest.raises(PlayerCommandFailed):
        await protocol.pause()


def _assert_not_interleaved(events: list[tuple[str, str]]) -> None:
    """Every transaction must end before the next one starts."""
    open_name: str | None = None
    for kind, name in events:
        if kind == "start":
            assert open_name is None, f"{name} started while {open_name} was running: {events}"
            open_name = name
        else:
            assert open_name == name
            open_name = None


async def test_transactions_never_interleave() -> None:
    client = RecordingClient(delay=0.01)
    protocol, _ = make_protocol(client)
    await asyncio.gather(
        protocol.play_media(media("Track 1")),
        protocol.play_media(media("Track 2")),  # a quick skip
        protocol.pause(),
        protocol.volume_set(30),
        protocol.stop(),
    )
    _assert_not_interleaved(client.events)
    assert [name for kind, name in client.events if kind == "start"].count("play") == 2


async def test_polling_skips_while_a_transaction_runs() -> None:
    client = RecordingClient(delay=0.02)
    protocol, _ = make_protocol(client)
    play = asyncio.create_task(protocol.play_media(media()))
    await asyncio.sleep(0.01)
    await protocol.poll()  # must not queue behind or interleave with the play transaction
    assert protocol._refresh_task is None
    await play
    await protocol.poll()
    assert protocol._refresh_task is not None
    await protocol._refresh_task
    _assert_not_interleaved(client.events)
    assert client.events[-2:] == [("start", "state"), ("end", "state")]


async def test_refresh_holds_the_transaction_lock() -> None:
    client = RecordingClient(delay=0.02)
    protocol, _ = make_protocol(client)
    await protocol.poll()
    await asyncio.sleep(0)
    await protocol.play_media(media())  # waits for the running poll
    await protocol.close()
    _assert_not_interleaved(client.events)


def _idle_option(provider: Any, enabled: bool) -> None:
    provider.pause_polling_when_idle = enabled


async def test_idle_polling_continues_by_default() -> None:
    client = RecordingClient()
    protocol, provider = make_protocol(client)
    _idle_option(provider, False)
    await protocol.refresh()
    assert protocol.needs_poll
    assert not client.closed


async def test_idle_option_pauses_polling_and_closes_the_connection() -> None:
    client = RecordingClient()
    protocol, provider = make_protocol(client)
    _idle_option(provider, True)
    await protocol.refresh()  # speaker idle (playing 3)
    assert protocol.idle_suspended
    assert not protocol.needs_poll
    assert client.closed


async def test_idle_option_keeps_polling_while_playing() -> None:
    client = RecordingClient()
    client.state["play"] = {"playing": 0, "position": 12}
    protocol, provider = make_protocol(client)
    _idle_option(provider, True)
    await protocol.refresh()
    assert protocol.needs_poll


async def test_commands_resume_polling() -> None:
    client = RecordingClient()
    protocol, provider = make_protocol(client)
    _idle_option(provider, True)
    await protocol.refresh()
    await protocol.volume_set(30)
    assert protocol.needs_poll
    await protocol.refresh()
    assert not protocol.needs_poll
    await protocol.play_media(media())
    assert protocol.needs_poll


async def test_stop_does_not_wake_an_idle_speaker() -> None:
    client = RecordingClient()
    protocol, provider = make_protocol(client)
    _idle_option(provider, True)
    await protocol.refresh()
    client.events.clear()
    await protocol.stop()
    assert ("start", "stop") not in client.events
    assert not protocol.needs_poll


async def test_play_waiting_behind_an_idle_poll_resumes_polling() -> None:
    client = RecordingClient(delay=0.02)
    protocol, provider = make_protocol(client)
    _idle_option(provider, True)
    poll = asyncio.create_task(protocol.refresh())
    await asyncio.sleep(0.005)  # the poll holds the lock and is about to pause polling
    await protocol.play_media(media())
    await poll
    assert protocol.needs_poll  # the play ran after the pause decision and resumed
    assert protocol.playback_state == PlaybackState.PLAYING
