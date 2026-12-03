"""Interactive setup flow for LG Music Flow."""
from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType

from .constants import CONF_HOSTS, CONF_STREAM_PORT, DEFAULT_HOSTS, DEFAULT_STREAM_PORT

if TYPE_CHECKING:
    from music_assistant.models.setup_flow import SetupSession

_ENTRIES = (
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
        default_value=DEFAULT_STREAM_PORT,
    ),
)


async def run_setup(session: SetupSession) -> None:
    """Collect initial device addresses and the stream port."""
    errors: dict[str, str] | None = None
    setup_data: dict[str, Any] = dict(session.context.setup_data)

    while True:
        entries = [
            replace(
                entry,
                value=setup_data.get(entry.key, entry.default_value),
            )
            for entry in _ENTRIES
        ]
        submitted = await session.form(
            entries,
            step_id="user",
            errors=errors,
            last_step=True,
        )

        hosts = [
            item.strip()
            for item in str(submitted[CONF_HOSTS]).split(",")
            if item.strip()
        ]
        try:
            port = int(submitted[CONF_STREAM_PORT])
        except (TypeError, ValueError):
            errors = {CONF_STREAM_PORT: "Enter a valid TCP port"}
            setup_data.update(submitted)
            continue

        if not hosts:
            errors = {CONF_HOSTS: "Enter at least one speaker IP address"}
            setup_data.update(submitted)
            continue
        if not 1024 <= port <= 65535:
            errors = {CONF_STREAM_PORT: "Enter a port between 1024 and 65535"}
            setup_data.update(submitted)
            continue

        setup_data.update(
            {
                CONF_HOSTS: ",".join(hosts),
                CONF_STREAM_PORT: port,
            }
        )
        await session.finish(setup_data)
        return
