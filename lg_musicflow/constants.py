"""Constants for legacy LG Music Flow speakers and the Music Assistant provider."""

from __future__ import annotations

from typing import Final

# Native controller protocol (TCP).
DEFAULT_PORT: Final = 9741
COMMAND_TIMEOUT: Final = 4.0
PLAYBACK_START_TIMEOUT: Final = 15.0

# PLAY_CMD "playctrl" values.
PLAY_CTRL_PLAY: Final = 0
PLAY_CTRL_PAUSE: Final = 1
PLAY_CTRL_STOP: Final = 2
PLAY_CTRL_PREV: Final = 3
PLAY_CTRL_NEXT: Final = 5

# PLAY_INFO "playing" values.
STATE_PLAYING: Final = 0
STATE_PAUSED: Final = 1
STATE_STOPPED: Final = 2
STATE_IDLE: Final = 3
STATE_BUFFERING: Final = 4

# The native volume scale. Set/readback of 53/54 was observed and the working Home
# Assistant integration treats the value as a percentage. Kept as a constant so that a
# different upper bound can be applied in one place if evidence shows otherwise.
NATIVE_VOLUME_MAX: Final = 100

# Setup data keys.
CONF_HOSTS: Final = "hosts"
CONF_STREAM_PORT: Final = "stream_port"
CONF_IDLE_STANDBY: Final = "pause_polling_when_idle"
CONF_EQUALISE_GROUP_VOLUME: Final = "equalise_group_volume"

# Public defaults. The host list is deliberately empty.
DEFAULT_HOSTS: Final = ""
DEFAULT_STREAM_PORT: Final = 8193
# LG soundbars treat any incoming connection as activity and stay awake. Off by default:
# Music Flow speakers (H3/H4/H5/H7) are not affected and keep their state current.
DEFAULT_IDLE_STANDBY: Final = False
# Off by default: speakers in different rooms may be balanced on purpose.
DEFAULT_EQUALISE_GROUP_VOLUME: Final = False

# Polling and identity retry.
POLL_INTERVAL: Final = 5
POLL_INTERVAL_UNAVAILABLE: Final = 30
IDENTITY_RETRY_INITIAL: Final = 15.0
IDENTITY_RETRY_MAX: Final = 300.0
# Read the group topology (PRODUCT_INFO) every this many polls, to follow groups formed or
# dissolved elsewhere (the LG app); it is also read right after every grouping change.
TOPOLOGY_REFRESH_POLLS: Final = 12
# Seconds to let the speakers settle after GROUP_SET/GROUP_DESTROY before reading back.
GROUP_SETTLE_DELAY: Final = 1.5
# Seconds after registering a speaker before checking that Music Assistant attached it.
ATTACH_CHECK_DELAY: Final = 10.0
