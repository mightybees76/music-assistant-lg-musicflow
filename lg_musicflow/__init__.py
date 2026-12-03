"""LG Music Flow community provider for Music Assistant."""
from __future__ import annotations

from typing import TYPE_CHECKING

from .provider import LGMusicFlowProvider

if TYPE_CHECKING:
    from music_assistant import MusicAssistant
    from music_assistant.models import ProviderInstanceType
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest


async def setup(
    mass: MusicAssistant,
    manifest: ProviderManifest,
    config: ProviderConfig,
) -> ProviderInstanceType:
    """Set up the provider instance."""
    return LGMusicFlowProvider(mass, manifest, config, set())
