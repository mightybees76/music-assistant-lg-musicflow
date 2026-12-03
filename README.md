# LG Music Flow for Music Assistant

Community player provider for legacy LG Music Flow speakers.

## Architecture

- One native `PlayerProtocol` per physical speaker.
- Stable protocol identity from the speaker's Wi-Fi MAC or UUID.
- Device identifiers allow Music Assistant to link native LG control to DLNA or other protocols for the same H5.
- One provider-wide H5 HTTP compatibility server, using port 8193 by default.
- Music Assistant Flow Mode plus the `/single/` probe and `/flow/` long-request split for seamless multi-track queues.

## Development status

Experimental. Initial testing targets the Music Assistant DEV SERVER nightly; production Music Assistant 2.10.15 remains separate.

## Acknowledgements

This provider builds on the protocol, device-control and HTTP streaming work in
[LG MusicFlow (Legacy) for Home Assistant](https://github.com/sidprax/ha-lg-musicflow),
a project created and maintained by [sidprax](https://github.com/sidprax).

The adapted work includes:

- the encrypted LG Music Flow controller protocol on TCP port 9741;
- speaker commands and state parsing;
- the `LOCAL_PLAY_URL` playback sequence;
- the H5-compatible HTTP range server; and
- the Music Assistant Flow Mode workaround that uses `/single/` for the speaker's startup probes and `/flow/` for the long-lived playback request.

The upstream Home Assistant integration is distributed under the MIT License.
See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The Music Assistant
provider integration in this repository is maintained by `mightybees76`.
