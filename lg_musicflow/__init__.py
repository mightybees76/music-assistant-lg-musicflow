"""LG Music Flow community provider for Music Assistant."""
from __future__ import annotations

from typing import TYPE_CHECKING

from .provider import LGMusicFlowProvider

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant
    from music_assistant.models.provider import ProviderManifest
    from music_assistant_models.config_entries import ProviderConfig


async def setup(
    mass: MusicAssistant,
    manifest: ProviderManifest,
    config: ProviderConfig,
) -> LGMusicFlowProvider:
    """Set up the provider."""
    return LGMusicFlowProvider(mass, manifest, config, set())
