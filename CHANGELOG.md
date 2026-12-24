# Changelog

## 0.6.1

### Fixed

- **Silent group playback when Music Assistant's leader was an LG member.** Music
  Assistant picks a sync group's leader from its member order (here the speaker listed
  first) and trusted this provider's cached view of the LG groups, read about once a
  minute. With the speakers grouped the other way round (master and member swapped), the
  stream went to the LG member: LEDs green, playback progressing in Spotify, no sound.
  - Before every playback the provider now reads the speakers' groups fresh. When the
    target is an LG member, or leads a different LG group from the one Music Assistant
    expects, the group is re-formed with the target as master first. A member played
    alone leaves its group (and a master left without members ends it).
  - Grouping changes read the speakers fresh too, so a stale "already this group" no
    longer skips the commands.
  - The group found at playback is logged at info level ("LG group before playback on
    ..."), and a correction as a warning.
  - A solo play on an ungrouped speaker reads only that speaker, so soundbars using the
    idle option are not woken.

## 0.6.0

Prepared for the Music Assistant community catalog.

### Added

- CI (`.github/workflows/ci.yml`): the tests inside the official server images (nightly and
  beta; stable 2.11 from its release), ruff lint and format, and the community catalog's
  install-and-load checks.
- Tests of the catalog's published limits on the manifest, its requirements and the icon.
- An icon (`lg_musicflow/icon.svg`).
- `RELEASING.md`: releases and admission to the community catalog.

### Fixed

- The stream server's accept loop from 0.5.2 traded asyncio's Server race for another one:
  cancelling a pending `loop.sock_accept` while a speaker reconnects logs "invalid state"
  (14 of 25 runs of the strengthened test). Connections are now accepted in an event-loop
  reader callback, which removing the reader cancels cleanly (0 of 25 runs).

## 0.5.3

Hardware logging confirmed that the H5 reports its volume only in `PRODUCT_INFO`
(`info.vol`); its `SETTING_INFO` reply carries no volume, so the 0.5.2 fallback is what
makes the volume known.

### Changed

- **Equalise volumes when a group forms** now acts once per native group: when Music
  Assistant forms it, or at its first playback since the provider saw it. LG groups
  survive restarts and can be formed with the LG app, and then Music Assistant never asks
  the provider to form them: playing to the leader (from Spotify Connect, for example)
  equalised nothing. Pause and resume, which restart playback, do not equalise again, so
  a speaker adjusted during a session keeps its level until the group changes (or the
  provider restarts).

## 0.5.2

### Fixed

- Speaker volumes are known from the start. After a (re)start Music Assistant had no
  volume for the H5s until it set one, so "Equalise volumes when a group forms" did
  nothing on the first group of a session. The volume is now also read from
  `PRODUCT_INFO` (`info.vol`, the fallback the working Home Assistant integration used)
  whenever `SETTING_INFO_REQ` does not report it: at discovery, on the minute-by-minute
  group check and right after a group forms.
- No more "Error on transport creation for incoming connection" when the provider reloads
  (for example after its setup is run again) during playback. Closing an asyncio Server
  while a speaker reconnects fails inside asyncio; the stream server now accepts
  connections with its own task and closes its listening socket before ending the
  speakers' connections. The HTTP handling is unchanged.

### Changed

- The `SETTING_INFO`, `FUNC_INFO` and `PRODUCT_INFO` replies are logged at debug level
  next to `PLAY_INFO`.

## 0.5.1

Hardware testing confirmed native LG groups (the leader passes the stream on to its
members; forming, dissolving and changing the leader all read back correctly) and
Universal Groups (one group-stream request per speaker, the LG about 3 seconds behind other
brands, members joining and leaving mid-play).

### Added

- Setup option **Equalise volumes when a group forms**, off by default. When speakers form
  a native LG group, or another speaker joins one, every speaker in it is set to the lowest
  of their volumes. Music Assistant's group volume (and Spotify Connect's slider) keeps the
  speakers' balance, so a group that starts even stays even. A speaker leaving changes no
  volumes, and a volume that cannot be set does not undo the group.

### Notes

- Members of a native group report themselves idle, but Music Assistant already shows the
  leader's playback state, position and track on synced members, so the provider does not
  mirror them itself.

## 0.5.0

### Added

- **Native LG grouping** (`PlayerFeature.SET_MEMBERS`). Grouping LG speakers in Music
  Assistant forms an LG multiroom group with the commands captured from the official app
  and verified on two H5 units: `GROUP_SET` with the group definition to the slave(s)
  first, then to the master; `GROUP_DESTROY` to every speaker to dissolve. The group is
  read back from the speakers (`PRODUCT_INFO` `groupid`/`spktype`) and must match. Groups
  formed elsewhere are followed (topology read every 12 polls, about a minute). A speaker
  in another group leaves it first; a joining slave releases its own stream. Groups of
  three or more use a slave list not yet seen from the app.
- **Universal Group members**: `/ugp/` streams are served through the shared-connection
  live path (each GET subscribes afresh at the live position).

## 0.4.0

### Added

- Spotify Connect (Music Assistant's Spotify Connect plugin) and radio. These arrive as live
  streams (`/source/` and `/single/` without a duration). Every GET of a `/source/` URL
  claims the live session again and a newer request takes it over, so the speaker's six
  startup probes must not reach Music Assistant one by one: the provider opens one upstream
  connection, caches its first 256 KiB to answer them and hands the connection to the long
  playback request. A reconnect opens a fresh connection. Tested against the exact probe
  sequence the H5 sent on hardware; not yet confirmed on hardware.

### Changed

- Universal Group (`/ugp/`) streams stay refused, now with their own message.

## 0.3.5

### Added

- Setup option **Pause polling when idle (soundbars)**, off by default. LG soundbars treat
  any incoming connection as activity and stay awake (found by the upstream Home Assistant
  integration). With the option on, polling stops and the connection is closed once a
  speaker is idle, and resumes with the next command from Music Assistant; a stop sent to
  an idle speaker does not wake it. Music Flow speakers (H3/H4/H5/H7) do not need it.

### Fixed

- Music Assistant Universal Group streams (`/ugp/`) are continuous like Spotify Connect;
  they were treated as a finite download and failed after 180 seconds. They are now
  refused at once as "not supported yet", together with the other live sources.

### Changed

- Tests and documentation use neutral placeholder names (Speaker A, Speaker B).

## 0.3.4

Hardware testing on two H5 units confirmed Flow Mode end to end: one `LOCAL_PLAY_URL` for a
whole queue, track changes tracked by Music Assistant to within a second or two, position
in seconds since the stream started, seeking, and two speakers streaming at once.

### Changed

- Pause now stops the speaker, and Music Assistant resumes by restarting the stream where
  it was (`stops_on_pause`). The H5 closes its HTTP connection the moment it pauses and
  can not resume a continuous stream at that offset: a real pause only worked after Music
  Assistant gave up on the stream, and a short one could not have resumed at all.
- Log messages and errors use the Music Assistant player name once the speaker is attached,
  instead of the name the speaker reports.

## 0.3.3

### Added

- A warning when a speaker was registered but Music Assistant did not attach it to a
  player (checked 10 seconds after registering). Music Assistant does this silently when
  the player the speaker links to, typically its DLNA or Chromecast player, is disabled.
  The warning names the speaker and says to enable that player, or to switch off just its
  DLNA/Chromecast output instead of disabling the whole player. A successful attach is
  logged at debug level.

## 0.3.2

Built against Music Assistant 2.11.0.dev2026120303 (Python 3.14) and the locally modified
Home Assistant integration (sidprax/ha-lg-musicflow 1.1.8).

### Fixed (players never appeared or could not play in 0.3.0)

- `DeviceInfo` is built with supported fields only; the MAC and IP address are identifiers.
- `on_attach(player)` and `on_detach()` match the current `PlayerProtocol`.
- Setup values are read with `get_setup_value()`. Music Assistant stores string setup data
  encrypted, so the speaker addresses previously reached the provider as an encrypted value.
- `play_media` resolves the stream URL with `mass.streams.resolve_stream_url()`;
  `PlayerMedia.uri` is not an HTTP URL in this Music Assistant version.

### Changed

- Flow Mode is declared with `playback_methods = {CONTINUOUS}`; the deprecated
  `requires_flow_mode` is gone.
- MP3 is the only codec offered. A non-MP3 Flow stream fails immediately with a clear
  error instead of being downloaded.
- Elapsed time is published from `PLAY_INFO.position`, which Music Assistant maps onto the
  queue in Flow Mode.
- Buffering (state 4) is reported as playing, not idle.
- Volume is read from `SETTING_INFO_REQ` and mute from `FUNC_INFO_REQ`, as in the working
  integration. `PRODUCT_INFO` is no longer sent every five seconds.
- Polling uses Music Assistant's poll scheduling but returns at once (a slow speaker
  cannot hold up other players), and backs off to 30 s while a speaker is unreachable.
- A per-player transaction lock keeps the seven-command play sequence, stop, pause, volume
  and polling from interleaving.
- A late `LOCAL_PLAY_URL` acknowledgement is accepted when the speaker retained the URL or
  moved to buffering/playing; a real failure raises `PlayerCommandFailed` and releases the
  stream object.
- A speaker whose identity cannot be read is not registered under an IP-derived id; it is
  retried with back-off. One failing speaker no longer affects the others.
- Setup accepts IPv4 addresses only, validates the port and has no default addresses.
- Stream server: 416 for ranges that would mean skipping live audio, an upstream read
  timeout, DEBUG-level request logs, 431 for oversized headers, IPv4-mapped peers, and
  releasing an object ends the connections still serving it.

- Live sources (Spotify Connect, radio) are refused at once with "not supported yet"
  instead of being downloaded until a 180-second timeout. Support is planned.

### Added

- Behavioural tests (protocol, client against a fake encrypted speaker, HTTP server over
  real sockets, player transactions, provider discovery, setup flow), plus a test that
  loads the provider in a real Music Assistant server when one is installed.
- Full Apache-2.0 licence text, the complete upstream MIT notice and attribution comments
  in the adapted files.

### Removed

- Source-text assertion tests, compiled artifacts and private information.
