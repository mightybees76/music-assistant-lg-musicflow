# LG Music Flow for Music Assistant

Community player provider for legacy LG Music Flow speakers.

## Architecture

- One native `PlayerProtocol` per physical speaker.
- Stable protocol identity from the speaker's Wi-Fi MAC or UUID.
- Device identifiers allow Music Assistant to link native LG control to DLNA/other protocols for the same H5.
- One provider-wide H5 HTTP compatibility server, default port 8193.
- Music Assistant Flow Mode plus the proven `/single/` probe and `/flow/` long-request split for seamless multi-track queues.

## Development status

Experimental. Tested first against the Music Assistant DEV SERVER nightly; production Music Assistant 2.10.15 remains separate.
