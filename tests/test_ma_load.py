"""Load the provider in a real Music Assistant server (skipped without one)."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import HAVE_MUSIC_ASSISTANT

pytestmark = pytest.mark.skipif(
    not HAVE_MUSIC_ASSISTANT, reason="needs the Music Assistant server package"
)


async def test_provider_manifest_is_loaded(mass: Any) -> None:
    manifest = mass.get_provider_manifest("lg_musicflow")
    assert manifest.domain == "lg_musicflow"
    assert manifest.has_setup_flow


def test_imports_against_the_real_server() -> None:
    from lg_musicflow import setup
    from lg_musicflow.player import LGMusicFlowProtocol
    from lg_musicflow.setup_flow import ENTRIES, run_setup
    from music_assistant.models.player_protocol import PlayerProtocol

    assert callable(setup) and callable(run_setup)
    assert issubclass(LGMusicFlowProtocol, PlayerProtocol)
    assert [entry.key for entry in ENTRIES] == [
        "hosts",
        "stream_port",
        "pause_polling_when_idle",
        "equalise_group_volume",
    ]
