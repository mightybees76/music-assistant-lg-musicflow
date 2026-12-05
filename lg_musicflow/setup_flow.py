"""Interactive setup flow for LG Music Flow."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType

from music_assistant.models.setup_flow import SetupFlowError

from .constants import (
    CONF_EQUALISE_GROUP_VOLUME,
    CONF_HOSTS,
    CONF_IDLE_STANDBY,
    CONF_STREAM_PORT,
    DEFAULT_EQUALISE_GROUP_VOLUME,
    DEFAULT_HOSTS,
    DEFAULT_IDLE_STANDBY,
    DEFAULT_STREAM_PORT,
)
from .validation import MAX_STREAM_PORT, MIN_STREAM_PORT, parse_hosts, parse_stream_port

if TYPE_CHECKING:
    from music_assistant.models.setup_flow import SetupSession

ENTRIES = (
    ConfigEntry(
        key=CONF_HOSTS,
        type=ConfigEntryType.STRING,
        label="Speaker IP addresses",
        description=(
            "Comma-separated IPv4 addresses of the LG Music Flow speakers, for example "
            "192.168.1.20,192.168.1.21. Give each speaker a fixed address in your router."
        ),
        required=True,
        default_value=DEFAULT_HOSTS,
    ),
    ConfigEntry(
        key=CONF_STREAM_PORT,
        type=ConfigEntryType.INTEGER,
        label="Compatibility stream port",
        description=(
            "TCP port of the HTTP server the speakers fetch audio from. It must be free on "
            "the Music Assistant host."
        ),
        required=True,
        default_value=DEFAULT_STREAM_PORT,
        range=(MIN_STREAM_PORT, MAX_STREAM_PORT),
    ),
    ConfigEntry(
        key=CONF_IDLE_STANDBY,
        type=ConfigEntryType.BOOLEAN,
        label="Pause polling when idle (soundbars)",
        description=(
            "LG soundbars stay awake while they are polled. Turn this on to stop polling and "
            "close the connection while a speaker is idle, so it can go to standby; changes "
            "made with the LG app or remote then show only after the next command from "
            "Music Assistant. Not needed for Music Flow speakers (H3, H4, H5, H7)."
        ),
        required=False,
        default_value=DEFAULT_IDLE_STANDBY,
    ),
    ConfigEntry(
        key=CONF_EQUALISE_GROUP_VOLUME,
        type=ConfigEntryType.BOOLEAN,
        label="Equalise volumes when a group forms",
        description=(
            "Set every speaker of a native LG group to the lowest of their volumes, once per "
            "group: when it forms, or at its first playback since the provider saw it. The "
            "group volume (and Spotify Connect) then move them together, and a speaker you "
            "adjust keeps its level until the group changes. Leave off if your speakers' "
            "volumes differ on purpose, for example in different rooms."
        ),
        required=False,
        default_value=DEFAULT_EQUALISE_GROUP_VOLUME,
    ),
)


def validate(submitted: dict[str, Any]) -> tuple[dict[str, Any], dict[str, SetupFlowError]]:
    """
    Validate submitted values.

    :return: The normalized values and the errors by field key (empty when valid).
    """
    errors: dict[str, SetupFlowError] = {}
    hosts = parse_hosts(submitted.get(CONF_HOSTS))
    if hosts.invalid is not None:
        errors[CONF_HOSTS] = SetupFlowError(
            f"'{hosts.invalid}' is not an IPv4 address. Enter IPv4 addresses only "
            "(hostnames and IPv6 addresses are not supported).",
            translation_key="invalid_ipv4",
            translation_args=[hosts.invalid],
        )
    elif not hosts.hosts:
        errors[CONF_HOSTS] = SetupFlowError(
            "Enter at least one speaker IPv4 address.", translation_key="hosts_required"
        )
    port = parse_stream_port(submitted.get(CONF_STREAM_PORT))
    if port is None:
        errors[CONF_STREAM_PORT] = SetupFlowError(
            f"Enter a port between {MIN_STREAM_PORT} and {MAX_STREAM_PORT}.",
            translation_key="invalid_port",
            translation_args=[str(MIN_STREAM_PORT), str(MAX_STREAM_PORT)],
        )
    values = {
        CONF_HOSTS: ",".join(hosts.hosts),
        CONF_STREAM_PORT: port,
        CONF_IDLE_STANDBY: submitted.get(CONF_IDLE_STANDBY) is True,
        CONF_EQUALISE_GROUP_VOLUME: submitted.get(CONF_EQUALISE_GROUP_VOLUME) is True,
    }
    return values, errors


async def run_setup(session: SetupSession) -> None:
    """Collect the speaker addresses and the stream port, then create the provider."""
    errors: dict[str, str | SetupFlowError] | None = None
    setup_data: dict[str, Any] = dict(session.context.setup_data)
    while True:
        entries = [
            replace(entry, value=setup_data.get(entry.key, entry.default_value))
            for entry in ENTRIES
        ]
        submitted = await session.form(entries, step_id="user", errors=errors, last_step=True)
        setup_data.update(submitted)
        values, field_errors = validate(submitted)
        if field_errors:
            errors = dict(field_errors)
            continue
        setup_data.update(values)
        try:
            await session.finish(setup_data)
            return
        except SetupFlowError as err:
            errors = {"base": err}
