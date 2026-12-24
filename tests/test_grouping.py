"""Native LG grouping: the group definition, topology and the provider's coordination."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fakes import SpeakerNetwork, make_provider
from music_assistant_models.enums import PlayerFeature
from music_assistant_models.errors import PlayerCommandFailed
from test_provider import INFO, SPEAKER_A, SPEAKER_B, FakeClient, setup_data

from lg_musicflow import provider as provider_module
from lg_musicflow.constants import TOPOLOGY_REFRESH_POLLS
from lg_musicflow.grouping import (
    GroupSlave,
    Topology,
    build_grinfo,
    group_id_for,
    parse_topology,
)

SPEAKER_C = "192.168.1.22"

# The structure the official app sent for one slave (verified against the capture and on
# two H5 units); the values here are placeholders.
ONE_SLAVE = (
    '<envelope><grnum>1</grnum><gr id="1"><groupid>20</groupid><grcol>1</grcol>'
    "<master><ipAddr>192.168.1.20</ipAddr><name>Speaker A</name>"
    "<device_id>MUSICFLOW/AA:BB:CC:00:00:09</device_id></master>"
    '<slave><num>1</num><item id="1"><ipAddr>192.168.1.21</ipAddr><model>NP8540</model>'
    "</item></slave><del><num>0</num></del></gr></envelope>"
)


def test_one_slave_definition_matches_the_app() -> None:
    built = build_grinfo(
        "192.168.1.20", "Speaker A", "AA:BB:CC:00:00:09", [GroupSlave("192.168.1.21", "NP8540")]
    )
    assert built == ONE_SLAVE


def test_several_slaves_are_numbered() -> None:
    built = build_grinfo(
        "192.168.1.20",
        "Speaker A",
        "AA:BB:CC:00:00:09",
        [GroupSlave("192.168.1.21", "NP8540"), GroupSlave("192.168.1.22", "NP8740")],
    )
    assert "<slave><num>2</num>" in built
    assert '<item id="2"><ipAddr>192.168.1.22</ipAddr><model>NP8740</model></item>' in built


def test_definition_escapes_names() -> None:
    built = build_grinfo("10.0.0.5", "Rock & <Roll>", "AA", [GroupSlave("10.0.0.6", "NP8540")])
    assert "<name>Rock &amp; &lt;Roll&gt;</name>" in built


def test_definition_needs_a_slave() -> None:
    with pytest.raises(ValueError):
        build_grinfo("10.0.0.5", "A", "AA", [])


def test_group_id_is_the_masters_last_octet() -> None:
    assert group_id_for("10.0.0.42") == 42


@pytest.mark.parametrize(
    ("info", "topology"),
    [
        ({"info": {"groupid": 76, "spktype": 1}}, Topology(76, 1)),
        ({"info": {"groupid": "76", "spktype": "2"}}, Topology(76, 2)),
        ({"info": {"groupid": 0, "spktype": 0}}, Topology(0, 0)),
        ({"info": {}}, Topology(0, 0)),
        ({}, Topology(0, 0)),
        ({"info": {"groupid": True, "spktype": None}}, Topology(0, 0)),
    ],
)
def test_parse_topology(info: dict[str, Any], topology: Topology) -> None:
    assert parse_topology(info) == topology


def test_topology_roles() -> None:
    assert Topology(76, 1).master and not Topology(76, 1).slave
    assert Topology(76, 2).slave and Topology(76, 2).grouped
    assert not Topology(0, 1).grouped  # no group id: alone
    assert not Topology(0, 0).grouped


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> SpeakerNetwork:
    monkeypatch.setattr(provider_module, "GROUP_SETTLE_DELAY", 0.0)
    FakeClient.offline = set()
    FakeClient.speaker_info = {
        **INFO,
        SPEAKER_C: {"modelname": "NP8740", "info": {"wirelessmac": "aa:bb:cc:00:00:03"}},
    }
    FakeClient.shared_network = SpeakerNetwork()
    monkeypatch.setattr(provider_module, "LGMusicFlowClient", FakeClient)
    return FakeClient.shared_network


async def _provider(hosts: list[str]) -> Any:
    provider = make_provider(setup_data())
    provider.hosts = hosts
    await provider.discover_players()
    return provider, {protocol.host: protocol for protocol in provider.speakers}


async def test_speakers_offer_native_grouping(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    a = speakers[SPEAKER_A]
    assert PlayerFeature.SET_MEMBERS in a.supported_features
    assert a.can_group_with == {provider.instance_id}
    assert a.prefer_native_grouping
    assert a.group_members == []
    await provider.unload()


async def test_form_a_group(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    await a.set_members(player_ids_to_add=[b.protocol_id])
    # the app's order: the slave first, then the master, both with the same definition
    assert network.commands == [("GROUP_SET", SPEAKER_B), ("GROUP_SET", SPEAKER_A)]
    assert network.grinfo[0] == network.grinfo[1]
    assert "<groupid>20</groupid>" in network.grinfo[0]
    assert "MUSICFLOW/AA:BB:CC:00:00:09" in network.grinfo[0]
    # read back from the speakers
    assert a.topology == Topology(20, 1)
    assert b.topology == Topology(20, 2)
    assert a.group_members == [a.protocol_id, b.protocol_id]
    assert b.synced_to == a.protocol_id
    assert b.group_members == []
    await provider.unload()


async def test_dissolve_a_group(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    await a.set_members(player_ids_to_add=[b.protocol_id])
    network.commands.clear()
    await a.set_members(player_ids_to_remove=[b.protocol_id])
    # with the last slave gone the group ends: GROUP_DESTROY to every speaker
    assert sorted(network.commands) == [("GROUP_DESTROY", SPEAKER_A), ("GROUP_DESTROY", SPEAKER_B)]
    assert a.group_members == [] and b.synced_to is None
    await provider.unload()


async def test_ungroup_a_slave(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    await a.set_members(player_ids_to_add=[b.protocol_id])
    await b.ungroup()  # Music Assistant's default: the leader removes the member
    assert a.group_members == []
    assert not a.topology.grouped and not b.topology.grouped
    await provider.unload()


async def test_leader_leaving_dissolves(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    await a.set_members(player_ids_to_add=[b.protocol_id])
    await a.ungroup()
    assert not a.topology.grouped and not b.topology.grouped
    await provider.unload()


async def test_add_a_third_speaker(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B, SPEAKER_C])
    a, b, c = speakers[SPEAKER_A], speakers[SPEAKER_B], speakers[SPEAKER_C]
    await a.set_members(player_ids_to_add=[b.protocol_id])
    network.commands.clear()
    await a.set_members(player_ids_to_add=[c.protocol_id])
    assert network.commands == [
        ("GROUP_SET", SPEAKER_B),
        ("GROUP_SET", SPEAKER_C),
        ("GROUP_SET", SPEAKER_A),
    ]
    assert "<slave><num>2</num>" in network.grinfo[-1]
    assert a.group_members == [a.protocol_id, b.protocol_id, c.protocol_id]
    # removing one of three keeps the others grouped
    network.commands.clear()
    await a.set_members(player_ids_to_remove=[b.protocol_id])
    assert network.commands[0] == ("GROUP_DESTROY", SPEAKER_B)
    assert a.group_members == [a.protocol_id, c.protocol_id]
    assert not b.topology.grouped
    await provider.unload()


async def test_member_of_another_group_leaves_it_first(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B, SPEAKER_C])
    a, b, c = speakers[SPEAKER_A], speakers[SPEAKER_B], speakers[SPEAKER_C]
    await b.set_members(player_ids_to_add=[c.protocol_id])  # B leads C
    network.commands.clear()
    await a.set_members(player_ids_to_add=[c.protocol_id])  # C moves to A
    assert network.commands[0] == ("GROUP_DESTROY", SPEAKER_C)
    assert a.group_members == [a.protocol_id, c.protocol_id]
    await provider.unload()


async def test_no_change_sends_nothing(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    await a.set_members(player_ids_to_remove=[b.protocol_id])  # nothing to dissolve
    await a.set_members(player_ids_to_add=[b.protocol_id])
    network.commands.clear()
    await a.set_members(player_ids_to_add=[b.protocol_id])  # already this group
    assert network.commands == []
    await provider.unload()


async def test_speakers_that_do_not_report_the_group_fail(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    network.group_set = lambda host, grinfo: None  # type: ignore[method-assign]
    with pytest.raises(PlayerCommandFailed, match="did not report the requested group"):
        await a.set_members(player_ids_to_add=[b.protocol_id])
    await provider.unload()


async def test_leader_without_bluetooth_mac_cannot_lead(network: SpeakerNetwork) -> None:
    FakeClient.speaker_info = {
        **INFO,
        SPEAKER_A: {"modelname": "NP8540", "info": {"wirelessmac": "aa:bb:cc:00:00:01"}},
    }
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    with pytest.raises(PlayerCommandFailed, match="Bluetooth MAC"):
        await a.set_members(player_ids_to_add=[b.protocol_id])
    assert network.commands == []
    await provider.unload()


async def test_joining_slave_releases_its_own_stream(network: SpeakerNetwork) -> None:
    from fakes import FakeStreamManager

    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    manager = FakeStreamManager()
    provider.stream_manager = manager
    b._current_object_id = "7"
    await a.set_members(player_ids_to_add=[b.protocol_id])
    assert manager.released == ["7"]
    provider.stream_manager = None
    await provider.unload()


async def test_group_formed_elsewhere_is_picked_up(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    # the LG app groups them
    grinfo = build_grinfo(SPEAKER_A, "A", "AA:BB", [GroupSlave(SPEAKER_B, "NP8540")])
    network.group_set(SPEAKER_B, grinfo)
    network.group_set(SPEAKER_A, grinfo)
    for protocol in (a, b):
        protocol._polls_since_topology = TOPOLOGY_REFRESH_POLLS - 1
        await protocol.refresh()
    assert a.group_members == [a.protocol_id, b.protocol_id]
    await provider.unload()


async def test_topology_read_at_discovery(network: SpeakerNetwork) -> None:
    grinfo = build_grinfo(SPEAKER_A, "A", "AA:BB", [GroupSlave(SPEAKER_B, "NP8540")])
    network.group_set(SPEAKER_B, grinfo)
    network.group_set(SPEAKER_A, grinfo)
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    assert speakers[SPEAKER_A].group_members == [
        speakers[SPEAKER_A].protocol_id,
        speakers[SPEAKER_B].protocol_id,
    ]
    await provider.unload()


async def test_grouping_waits_for_a_running_play(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    for protocol in (a, b):
        protocol.client.delay = 0.01
    async with b._transaction_lock:  # B is mid-transaction
        task = asyncio.create_task(a.set_members(player_ids_to_add=[b.protocol_id]))
        await asyncio.sleep(0.05)
        assert not task.done()
        assert network.commands == []
    await task
    assert a.group_members == [a.protocol_id, b.protocol_id]
    await provider.unload()


def _volumes(speakers: dict[str, Any], levels: dict[str, int]) -> None:
    for host, level in levels.items():
        speakers[host]._attr_volume_level = level
        speakers[host].client.state["settings"]["vol"] = level


def _volume_commands(speakers: dict[str, Any]) -> dict[str, int]:
    return {
        host: protocol.client.state["settings"]["vol"]
        for host, protocol in speakers.items()
        if ("start", "volume") in protocol.client.events
    }


async def test_volumes_are_left_alone_by_default(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    assert provider.equalise_group_volume is False
    _volumes(speakers, {SPEAKER_A: 40, SPEAKER_B: 25})
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    await a.set_members(player_ids_to_add=[b.protocol_id])
    assert _volume_commands(speakers) == {}
    assert (a.volume_level, b.volume_level) == (40, 25)
    await provider.unload()


async def test_forming_a_group_sets_the_lowest_volume(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    provider.equalise_group_volume = True
    _volumes(speakers, {SPEAKER_A: 40, SPEAKER_B: 25})
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    await a.set_members(player_ids_to_add=[b.protocol_id])
    # only the louder speaker is changed, and never upwards
    assert _volume_commands(speakers) == {SPEAKER_A: 25}
    assert (a.volume_level, b.volume_level) == (25, 25)
    await provider.unload()


async def test_the_leader_can_be_the_quietest(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    provider.equalise_group_volume = True
    _volumes(speakers, {SPEAKER_A: 12, SPEAKER_B: 30})
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    await a.set_members(player_ids_to_add=[b.protocol_id])
    assert _volume_commands(speakers) == {SPEAKER_B: 12}
    await provider.unload()


async def test_a_joining_speaker_equalises_the_whole_group(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B, SPEAKER_C])
    provider.equalise_group_volume = True
    _volumes(speakers, {SPEAKER_A: 30, SPEAKER_B: 30, SPEAKER_C: 18})
    a, b, c = speakers[SPEAKER_A], speakers[SPEAKER_B], speakers[SPEAKER_C]
    await a.set_members(player_ids_to_add=[b.protocol_id])
    await a.set_members(player_ids_to_add=[c.protocol_id])
    assert (a.volume_level, b.volume_level, c.volume_level) == (18, 18, 18)
    await provider.unload()


async def test_leaving_does_not_change_volumes(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    await a.set_members(player_ids_to_add=[b.protocol_id])
    provider.equalise_group_volume = True
    _volumes(speakers, {SPEAKER_A: 40, SPEAKER_B: 25})
    await a.set_members(player_ids_to_remove=[b.protocol_id])
    assert _volume_commands(speakers) == {}
    await provider.unload()


async def test_a_speaker_leaving_a_larger_group_changes_no_volumes(
    network: SpeakerNetwork,
) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B, SPEAKER_C])
    a, b, c = speakers[SPEAKER_A], speakers[SPEAKER_B], speakers[SPEAKER_C]
    await a.set_members(player_ids_to_add=[b.protocol_id, c.protocol_id])
    provider.equalise_group_volume = True
    _volumes(speakers, {SPEAKER_A: 40, SPEAKER_B: 10, SPEAKER_C: 25})
    await a.set_members(player_ids_to_remove=[b.protocol_id])
    assert _volume_commands(speakers) == {}
    assert (a.volume_level, c.volume_level) == (40, 25)
    await provider.unload()


async def test_unknown_volumes_are_not_equalised(network: SpeakerNetwork) -> None:
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    provider.equalise_group_volume = True
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    a._attr_volume_level = None
    b._attr_volume_level = None
    await a.set_members(player_ids_to_add=[b.protocol_id])
    assert _volume_commands(speakers) == {}
    assert a.group_members == [a.protocol_id, b.protocol_id]
    await provider.unload()


async def test_a_failed_volume_does_not_undo_the_group(network: SpeakerNetwork) -> None:
    from lg_musicflow.exceptions import LGMusicFlowError

    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    provider.equalise_group_volume = True
    _volumes(speakers, {SPEAKER_A: 40, SPEAKER_B: 25})
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]

    async def fail(volume: int) -> None:
        raise LGMusicFlowError("timed out")

    a.client.async_set_volume = fail
    await a.set_members(player_ids_to_add=[b.protocol_id])
    assert a.group_members == [a.protocol_id, b.protocol_id]
    await provider.unload()


def _info_with_volume(volumes: dict[str, int]) -> dict[str, Any]:
    info = dict(FakeClient.speaker_info)
    for host, volume in volumes.items():
        entry = dict(info[host])
        entry["info"] = {**entry.get("info", {}), "vol": volume}
        info[host] = entry
    return info


async def test_volume_known_from_discovery(network: SpeakerNetwork) -> None:
    FakeClient.speaker_info = _info_with_volume({SPEAKER_A: 33, SPEAKER_B: 21})
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    # known before any poll and before Music Assistant sets one
    assert speakers[SPEAKER_A].volume_level == 33
    assert speakers[SPEAKER_B].volume_level == 21
    await provider.unload()


async def test_settings_without_volume_keep_the_product_info_volume(
    network: SpeakerNetwork,
) -> None:
    FakeClient.speaker_info = _info_with_volume({SPEAKER_A: 33})
    provider, speakers = await _provider([SPEAKER_A])
    a = speakers[SPEAKER_A]
    a.client.state["settings"] = {}  # an H5 whose settings reply has no "vol"
    await a.refresh()
    assert a.volume_level == 33
    # the minute-by-minute PRODUCT_INFO read follows a change made elsewhere
    FakeClient.speaker_info = _info_with_volume({SPEAKER_A: 45})
    a._polls_since_topology = TOPOLOGY_REFRESH_POLLS - 1
    await a.refresh()
    assert a.volume_level == 45
    await provider.unload()


async def test_settings_volume_wins_once_reported(network: SpeakerNetwork) -> None:
    FakeClient.speaker_info = _info_with_volume({SPEAKER_A: 33})
    provider, speakers = await _provider([SPEAKER_A])
    a = speakers[SPEAKER_A]
    a.client.state["settings"] = {"vol": 50}
    await a.refresh()
    assert a.volume_level == 50
    a._polls_since_topology = TOPOLOGY_REFRESH_POLLS - 1
    await a.refresh()  # PRODUCT_INFO still says 33: the settings' value stands
    assert a.volume_level == 50
    await provider.unload()


async def test_equalise_right_after_a_restart(network: SpeakerNetwork) -> None:
    """The hardware case: no volume set from Music Assistant since the provider loaded."""
    FakeClient.speaker_info = _info_with_volume({SPEAKER_A: 40, SPEAKER_B: 25})
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    provider.equalise_group_volume = True
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    for protocol in (a, b):
        protocol.client.state["settings"] = {}
        await protocol.refresh()
    await a.set_members(player_ids_to_add=[b.protocol_id])
    assert (a.volume_level, b.volume_level) == (25, 25)
    await provider.unload()


def _media() -> Any:
    from music_assistant_models.player import PlayerMedia

    return PlayerMedia(uri="spotify-connect", title="Track", artist="Artist", duration=0)


async def _existing_group_provider(
    network: SpeakerNetwork, volumes: dict[str, int]
) -> tuple[Any, Any, Any]:
    """Speakers that are already grouped (LEDs green) when the provider starts."""
    from fakes import FakeStreamManager

    grinfo = build_grinfo(SPEAKER_A, "A", "AA:BB", [GroupSlave(SPEAKER_B, "NP8540")])
    network.group_set(SPEAKER_B, grinfo)
    network.group_set(SPEAKER_A, grinfo)
    FakeClient.speaker_info = _info_with_volume(volumes)
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    provider.equalise_group_volume = True
    provider.stream_manager = FakeStreamManager()
    provider.mass.streams.url = "http://192.168.1.10:8097/source/s/spotify/p.mp3"
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    for protocol in (a, b):
        protocol.client.state["settings"] = {}  # the H5's settings carry no volume
    return provider, a, b


async def test_existing_group_is_equalised_at_its_first_play(network: SpeakerNetwork) -> None:
    """The hardware case: grouped since before the restart, then Spotify on the leader."""
    provider, a, b = await _existing_group_provider(network, {SPEAKER_A: 40, SPEAKER_B: 25})
    assert a.group_members == [a.protocol_id, b.protocol_id]
    await a.play_media(_media())
    assert (a.volume_level, b.volume_level) == (25, 25)
    provider.stream_manager = None
    await provider.unload()


async def test_equalised_once_so_adjustments_survive_pause_and_resume(
    network: SpeakerNetwork,
) -> None:
    provider, a, b = await _existing_group_provider(network, {SPEAKER_A: 40, SPEAKER_B: 25})
    await a.play_media(_media())
    await b.volume_set(35)  # the listener raises one speaker during the session
    await a.stop()  # pause = stop ...
    await a.play_media(_media())  # ... and resume = play again
    assert (a.volume_level, b.volume_level) == (25, 35)
    provider.stream_manager = None
    await provider.unload()


async def test_group_formed_in_music_assistant_is_not_equalised_twice(
    network: SpeakerNetwork,
) -> None:
    from fakes import FakeStreamManager

    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    provider.equalise_group_volume = True
    provider.stream_manager = FakeStreamManager()
    a, b = speakers[SPEAKER_A], speakers[SPEAKER_B]
    _volumes(speakers, {SPEAKER_A: 40, SPEAKER_B: 25})
    await a.set_members(player_ids_to_add=[b.protocol_id])  # equalised here
    await b.volume_set(30)
    await a.play_media(_media())  # the first play of the same group: not again
    assert (a.volume_level, b.volume_level) == (25, 30)
    provider.stream_manager = None
    await provider.unload()


async def test_a_changed_group_is_equalised_again(network: SpeakerNetwork) -> None:
    provider, a, b = await _existing_group_provider(network, {SPEAKER_A: 40, SPEAKER_B: 25})
    await a.play_media(_media())
    await b.volume_set(35)
    # dissolved and formed again with the LG app, picked up by the group check
    network.group_destroy(SPEAKER_A)
    network.group_destroy(SPEAKER_B)
    for protocol in (a, b):
        await protocol.async_read_topology()
    grinfo = build_grinfo(SPEAKER_A, "A", "AA:BB", [GroupSlave(SPEAKER_B, "NP8540")])
    network.group_set(SPEAKER_B, grinfo)
    network.group_set(SPEAKER_A, grinfo)
    for protocol in (a, b):
        await protocol.async_read_topology()
    await a.play_media(_media())
    assert (a.volume_level, b.volume_level) == (25, 25)
    provider.stream_manager = None
    await provider.unload()


async def test_no_equalising_at_play_when_the_option_is_off(network: SpeakerNetwork) -> None:
    provider, a, b = await _existing_group_provider(network, {SPEAKER_A: 40, SPEAKER_B: 25})
    provider.equalise_group_volume = False
    await a.play_media(_media())
    assert (a.volume_level, b.volume_level) == (40, 25)
    provider.stream_manager = None
    await provider.unload()


async def test_ungrouped_play_changes_no_volume(network: SpeakerNetwork) -> None:
    from fakes import FakeStreamManager

    FakeClient.speaker_info = _info_with_volume({SPEAKER_A: 40, SPEAKER_B: 25})
    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    provider.equalise_group_volume = True
    provider.stream_manager = FakeStreamManager()
    await speakers[SPEAKER_A].play_media(_media())
    assert speakers[SPEAKER_A].volume_level == 40
    provider.stream_manager = None
    await provider.unload()


async def test_unknown_volumes_are_tried_again_at_the_next_play(network: SpeakerNetwork) -> None:
    provider, a, b = await _existing_group_provider(network, {})
    a._attr_volume_level = None
    b._attr_volume_level = None
    await a.play_media(_media())  # nothing known: not equalised, not marked done
    a._attr_volume_level = 40
    b._attr_volume_level = 25
    await a.play_media(_media())
    assert (a.volume_level, b.volume_level) == (25, 25)
    provider.stream_manager = None
    await provider.unload()


# --- the group is read fresh before playback and before grouping (0.6.1) -------------


def _lg_app_groups(network: SpeakerNetwork, master: str, slave: str) -> None:
    """Group the speakers behind the provider's back (the LG app, a restart)."""
    grinfo = build_grinfo(master, "M", "AA:BB", [GroupSlave(slave, "NP8540")])
    network.group_set(slave, grinfo)
    network.group_set(master, grinfo)


async def _playing_provider(network: SpeakerNetwork) -> tuple[Any, Any, Any]:
    from fakes import FakeStreamManager

    provider, speakers = await _provider([SPEAKER_A, SPEAKER_B])
    provider.stream_manager = FakeStreamManager()
    provider.mass.streams.url = "http://192.168.1.10:8097/source/s/spotify/p.mp3"
    return provider, speakers[SPEAKER_A], speakers[SPEAKER_B]


def _played(protocol: Any) -> bool:
    return ("start", "play") in protocol.client.events


async def test_stream_never_goes_to_an_lg_member(network: SpeakerNetwork) -> None:
    """
    The hardware case: Music Assistant's group lists Karaoke first, so Karaoke leads in
    Music Assistant, but the speakers have Fridge as LG master and Karaoke as member.
    """
    provider, fridge, karaoke = await _playing_provider(network)
    await karaoke.set_members(player_ids_to_add=[fridge.protocol_id])  # cache: Karaoke leads
    _lg_app_groups(network, master=SPEAKER_A, slave=SPEAKER_B)  # reality: Fridge leads
    assert karaoke.group_members == [karaoke.protocol_id, fridge.protocol_id]  # stale view
    network.commands.clear()
    await karaoke.play_media(_media())
    # re-formed with the speaker Music Assistant plays to as master, then played
    assert network.commands[-2:] == [("GROUP_SET", SPEAKER_A), ("GROUP_SET", SPEAKER_B)]
    assert "<master><ipAddr>192.168.1.21</ipAddr>" in network.grinfo[-1]
    assert karaoke.topology.master and fridge.topology.slave
    assert _played(karaoke) and not _played(fridge)
    provider.stream_manager = None
    await provider.unload()


async def test_a_member_played_alone_leaves_its_group(network: SpeakerNetwork) -> None:
    provider, a, b = await _playing_provider(network)
    _lg_app_groups(network, master=SPEAKER_A, slave=SPEAKER_B)  # not yet seen
    assert b.group_members == [] and not b.topology.grouped
    await b.play_media(_media())
    # the master would be left alone, so the group ends
    assert sorted(network.commands[-2:]) == [
        ("GROUP_DESTROY", SPEAKER_A),
        ("GROUP_DESTROY", SPEAKER_B),
    ]
    assert not a.topology.grouped and not b.topology.grouped
    assert _played(b)
    provider.stream_manager = None
    await provider.unload()


async def test_a_correct_group_is_left_alone(network: SpeakerNetwork) -> None:
    provider, a, b = await _playing_provider(network)
    await a.set_members(player_ids_to_add=[b.protocol_id])
    network.commands.clear()
    await a.play_media(_media())
    assert network.commands == []  # read, not re-formed
    assert _played(a)
    provider.stream_manager = None
    await provider.unload()


async def test_a_solo_play_reads_only_its_own_speaker(network: SpeakerNetwork) -> None:
    provider, a, b = await _playing_provider(network)
    b.client.events.clear()
    await a.play_media(_media())
    assert ("start", "product_info") not in b.client.events  # a soundbar stays asleep
    assert _played(a)
    provider.stream_manager = None
    await provider.unload()


async def test_grouping_reads_the_speakers_first(network: SpeakerNetwork) -> None:
    """A stale "already this group" must not skip the commands."""
    provider, a, b = await _playing_provider(network)
    await a.set_members(player_ids_to_add=[b.protocol_id])
    network.group_destroy(SPEAKER_A)  # dissolved in the LG app
    network.group_destroy(SPEAKER_B)
    network.commands.clear()
    await a.set_members(player_ids_to_add=[b.protocol_id])
    assert network.commands == [("GROUP_SET", SPEAKER_B), ("GROUP_SET", SPEAKER_A)]
    assert a.group_members == [a.protocol_id, b.protocol_id]
    provider.stream_manager = None
    await provider.unload()


async def test_the_group_is_logged_at_playback(
    network: SpeakerNetwork, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    caplog.set_level(logging.INFO)
    provider, fridge, karaoke = await _playing_provider(network)
    await karaoke.set_members(player_ids_to_add=[fridge.protocol_id])
    _lg_app_groups(network, master=SPEAKER_A, slave=SPEAKER_B)
    await karaoke.play_media(_media())
    assert f"LG group before playback on {karaoke.label}: LG member of the group led by" in (
        caplog.text
    )
    assert "re-forming the LG group" in caplog.text
    provider.stream_manager = None
    await provider.unload()


async def test_a_failed_correction_does_not_play(network: SpeakerNetwork) -> None:
    provider, fridge, karaoke = await _playing_provider(network)
    await karaoke.set_members(player_ids_to_add=[fridge.protocol_id])
    _lg_app_groups(network, master=SPEAKER_A, slave=SPEAKER_B)
    network.group_set = lambda host, grinfo: None  # type: ignore[method-assign]
    with pytest.raises(PlayerCommandFailed):
        await karaoke.play_media(_media())
    assert not _played(karaoke)
    provider.stream_manager = None
    await provider.unload()
