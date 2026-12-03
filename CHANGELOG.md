# Changelog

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
