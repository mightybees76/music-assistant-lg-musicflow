"""LG Music Flow community provider for Music Assistant."""
from __future__ import annotations

from typing import TYPE_CHECKING

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType

from .provider import (
    CONF_HOSTS,
    CONF_STREAM_PORT,
    DEFAULT_HOSTS,
    LGMusicFlowProvider,
)

if TYPE_CHECKING:
    from music_assistant import MusicAssistant
    from music_assistant.models import ProviderInstanceType
    from music_assistant_models.config_entries import ConfigValueType, ProviderConfig
    from music_assistant_models.provider import ProviderManifest


async def setup(
    mass: MusicAssistant,
    manifest: ProviderManifest,
    config: ProviderConfig,
) -> ProviderInstanceType:
    """Set up the provider instance."""
    return LGMusicFlowProvider(mass, manifest, config, set())


async def get_config_entries(
    mass: MusicAssistant,
    instance_id: str | None = None,
    action: str | None = None,
    values: dict[str, ConfigValueType] | None = None,
) -> tuple[ConfigEntry, ...]:
    """Return provider configuration entries."""
    # The parameters are part of the MA provider setup contract.
    del mass, instance_id, action, values
    return (
        ConfigEntry(
            key=CONF_HOSTS,
            type=ConfigEntryType.STRING,
            label="Speaker IP addresses",
            description=(
                "Comma-separated LG Music Flow speaker addresses, "
                "for example 192.168.1.76,192.168.1.75"
            ),
            required=True,
            default_value=DEFAULT_HOSTS,
        ),
        ConfigEntry(
            key=CONF_STREAM_PORT,
            type=ConfigEntryType.INTEGER,
            label="Compatibility stream port",
            description="One provider-wide H5 HTTP compatibility server.",
            required=True,
            default_value=8192,
        ),
    )
