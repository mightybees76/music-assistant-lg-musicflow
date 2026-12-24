"""Provider: settings, per-speaker isolation, deferred identity and unload."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
from fakes import RecordingClient, SpeakerNetwork, encrypt, make_provider

from lg_musicflow import provider as provider_module
from lg_musicflow.exceptions import LGMusicFlowError

SPEAKER_A = "192.168.1.20"
SPEAKER_B = "192.168.1.21"
INFO = {
    SPEAKER_A: {
        "modelname": "NP8540",
        "petname": "Speaker A",
        "info": {"wirelessmac": "aa:bb:cc:00:00:01", "btmac": "aa:bb:cc:00:00:09"},
    },
    SPEAKER_B: {
        "modelname": "NP8540",
        "petname": "Speaker B",
        "info": {"wirelessmac": "aa:bb:cc:00:00:02", "btmac": "aa:bb:cc:00:00:08"},
    },
}


class FakeClient(RecordingClient):
    offline: set[str] = set()
    speaker_info = INFO
    shared_network: SpeakerNetwork | None = None

    def __init__(self, host: str, *args: Any, **kwargs: Any) -> None:
        super().__init__(host)
        self.network = self.shared_network
        self.volume_set_to: int | None = None

    async def async_get_product_info(self) -> dict[str, Any]:
        self.events.append(("start", "product_info"))
        if self.host in self.offline:
            raise LGMusicFlowError(f"Connection to {self.host}:9741 failed")
        info = self.speaker_info[self.host]
        if self.volume_set_to is not None:
            # like the H5: PRODUCT_INFO reports the current volume
            info = {**info, "info": {**info.get("info", {}), "vol": self.volume_set_to}}
        if self.network is not None:
            return self.network.product_info(self.host, info)
        return info

    async def async_set_volume(self, volume: int) -> None:
        self.volume_set_to = volume
        await super().async_set_volume(volume)


@pytest.fixture
def fake_client(monkeypatch: pytest.MonkeyPatch) -> type[FakeClient]:
    FakeClient.offline = set()
    FakeClient.speaker_info = dict(INFO)
    FakeClient.shared_network = SpeakerNetwork()
    monkeypatch.setattr(provider_module, "LGMusicFlowClient", FakeClient)
    return FakeClient


def setup_data(hosts: str = f"{SPEAKER_A},{SPEAKER_B}") -> dict[str, Any]:
    # string setup values are stored encrypted by Music Assistant
    return {"hosts": encrypt(hosts), "stream_port": 8193}


def test_settings_are_read_decrypted() -> None:
    provider = make_provider(setup_data())
    hosts, port = provider._read_settings()
    assert hosts == [SPEAKER_A, SPEAKER_B]
    assert port == 8193


def test_invalid_hosts_are_not_used() -> None:
    provider = make_provider(setup_data(f"{SPEAKER_A},speaker.local,{SPEAKER_B}"))
    hosts, _ = provider._read_settings()
    assert hosts == [SPEAKER_A]


def test_idle_option_is_off_by_default() -> None:
    provider = make_provider(setup_data())
    assert provider.pause_polling_when_idle is False


async def test_idle_option_is_read() -> None:
    provider = make_provider({**setup_data(), "pause_polling_when_idle": True})
    provider.stream_manager = None
    provider.hosts, _ = provider._read_settings()
    from lg_musicflow import provider as module

    class NoServer:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def async_start(self) -> None:
            return

    original = module.LGMusicFlowStreamManager
    module.LGMusicFlowStreamManager = NoServer  # type: ignore[misc,assignment]
    try:
        await provider.handle_async_init()
    finally:
        module.LGMusicFlowStreamManager = original  # type: ignore[misc]
    assert provider.pause_polling_when_idle is True
    assert provider.equalise_group_volume is False


async def test_equalise_option_is_read() -> None:
    provider = make_provider({**setup_data(), "equalise_group_volume": True})
    provider.hosts, _ = provider._read_settings()
    from lg_musicflow import provider as module

    class NoServer:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def async_start(self) -> None:
            return

    original = module.LGMusicFlowStreamManager
    module.LGMusicFlowStreamManager = NoServer  # type: ignore[misc,assignment]
    try:
        await provider.handle_async_init()
    finally:
        module.LGMusicFlowStreamManager = original  # type: ignore[misc]
    assert provider.equalise_group_volume is True


def test_no_default_speakers() -> None:
    provider = make_provider({})
    hosts, port = provider._read_settings()
    assert hosts == []
    assert port == 8193


async def test_discovery_registers_both_speakers(fake_client: type[FakeClient]) -> None:
    provider = make_provider(setup_data())
    provider.hosts = [SPEAKER_A, SPEAKER_B]
    await provider.discover_players()
    assert sorted(provider.mass.players.registered) == [
        "lg_musicflow_aabbcc000001",
        "lg_musicflow_aabbcc000002",
    ]
    assert provider._pending == {}
    await provider.unload()


async def test_offline_speaker_does_not_block_the_other(fake_client: type[FakeClient]) -> None:
    fake_client.offline = {SPEAKER_B}
    provider = make_provider(setup_data())
    provider.hosts = [SPEAKER_A, SPEAKER_B]
    await provider.discover_players()
    assert list(provider.mass.players.registered) == ["lg_musicflow_aabbcc000001"]
    # no IP-derived protocol was registered for the offline speaker
    assert SPEAKER_B in provider._pending
    assert provider._retry_task is not None
    await provider.unload()


async def test_deferred_speaker_is_registered_once_reachable(
    fake_client: type[FakeClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(provider_module, "IDENTITY_RETRY_INITIAL", 0.0)
    fake_client.offline = {SPEAKER_B}
    provider = make_provider(setup_data())
    provider.hosts = [SPEAKER_A, SPEAKER_B]
    await provider.discover_players()
    fake_client.offline = set()
    provider._pending[SPEAKER_B] = (0.0, 0.0)
    await asyncio.wait_for(provider._retry_task, 5)
    assert "lg_musicflow_aabbcc000002" in provider.mass.players.registered
    assert provider._pending == {}
    await provider.unload()


async def test_speaker_without_mac_is_deferred(fake_client: type[FakeClient]) -> None:
    fake_client.speaker_info = {**INFO, SPEAKER_B: {"modelname": "NP8540", "info": {}}}
    provider = make_provider(setup_data())
    provider.hosts = [SPEAKER_A, SPEAKER_B]
    await provider.discover_players()
    assert list(provider.mass.players.registered) == ["lg_musicflow_aabbcc000001"]
    assert SPEAKER_B in provider._pending
    await provider.unload()


async def test_unexpected_error_is_isolated(
    fake_client: type[FakeClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = make_provider(setup_data())
    provider.hosts = [SPEAKER_A, SPEAKER_B]
    original = provider.mass.players.register

    async def register(protocol: Any) -> None:
        if protocol.host == SPEAKER_A:
            raise RuntimeError("boom")
        await original(protocol)

    monkeypatch.setattr(provider.mass.players, "register", register)
    await provider.discover_players()
    assert list(provider.mass.players.registered) == ["lg_musicflow_aabbcc000002"]
    await provider.unload()


async def test_detached_protocol_is_registered_again(fake_client: type[FakeClient]) -> None:
    provider = make_provider(setup_data())
    provider.hosts = [SPEAKER_A]
    await provider.discover_players()
    protocol = provider.mass.players.registered.pop("lg_musicflow_aabbcc000001")
    await provider.discover_players()
    # the same object comes back, with no second PRODUCT_INFO identity read
    assert provider.mass.players.registered["lg_musicflow_aabbcc000001"] is protocol
    await provider.unload()


async def test_same_mac_on_two_addresses(fake_client: type[FakeClient]) -> None:
    fake_client.speaker_info = {**INFO, SPEAKER_B: INFO[SPEAKER_A]}
    provider = make_provider(setup_data())
    provider.hosts = [SPEAKER_A]
    await provider.discover_players()
    provider.hosts = [SPEAKER_A, SPEAKER_B]
    await provider.discover_players()
    assert len(provider.mass.players.registered) == 1
    assert provider._protocols_by_host.keys() == {SPEAKER_A}
    await provider.unload()


async def test_unload_closes_everything(fake_client: type[FakeClient]) -> None:
    provider = make_provider(setup_data())
    provider.hosts = [SPEAKER_A, SPEAKER_B]
    await provider.discover_players()
    protocols = list(provider._protocols_by_host.values())
    await provider.unload()
    assert all(protocol.client.closed for protocol in protocols)
    assert provider.mass.players.registered == {}


async def _run_attach_checks(provider: Any) -> None:
    await asyncio.gather(*provider._attach_checks)


async def test_warns_when_ma_does_not_attach(
    fake_client: type[FakeClient],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(provider_module, "ATTACH_CHECK_DELAY", 0.0)
    caplog.set_level(logging.DEBUG)
    provider = make_provider(setup_data())
    provider.hosts = [SPEAKER_A]
    provider.mass.players.attach = False  # the linked player is disabled
    await provider.discover_players()
    await _run_attach_checks(provider)
    assert "did not attach it to a player" in caplog.text
    assert "disabled" in caplog.text
    assert SPEAKER_A in caplog.text
    await provider.unload()


async def test_no_warning_when_attached(
    fake_client: type[FakeClient],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(provider_module, "ATTACH_CHECK_DELAY", 0.0)
    caplog.set_level(logging.DEBUG)
    provider = make_provider(setup_data())
    provider.hosts = [SPEAKER_A, SPEAKER_B]
    await provider.discover_players()
    await _run_attach_checks(provider)
    assert "did not attach" not in caplog.text
    assert "is attached to player" in caplog.text
    await provider.unload()


async def test_enabling_the_player_registers_again_and_attaches(
    fake_client: type[FakeClient],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(provider_module, "ATTACH_CHECK_DELAY", 0.0)
    provider = make_provider(setup_data())
    provider.hosts = [SPEAKER_A]
    provider.mass.players.attach = False
    await provider.discover_players()
    await _run_attach_checks(provider)
    # the user enables the player: Music Assistant runs the provider's discovery again
    provider.mass.players.attach = True
    caplog.set_level(logging.DEBUG)
    await provider.discover_players()
    await _run_attach_checks(provider)
    protocol = provider._protocols_by_host[SPEAKER_A]
    assert protocol.player is not None
    assert provider.mass.players.register_calls == [protocol.protocol_id] * 2
    assert "is attached to player" in caplog.text
    await provider.unload()


async def test_unload_cancels_pending_attach_checks(fake_client: type[FakeClient]) -> None:
    provider = make_provider(setup_data())
    provider.hosts = [SPEAKER_A]
    await provider.discover_players()
    tasks = set(provider._attach_checks)
    assert tasks
    await provider.unload()
    await asyncio.sleep(0)
    assert all(task.cancelled() for task in tasks)
    assert not provider._attach_checks
