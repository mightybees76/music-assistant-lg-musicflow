# LG Music Flow for Music Assistant

Early community-provider repository targeting Music Assistant's current `PlayerProtocol` architecture.

## Current scope

- Manual speaker addresses: Fridge `192.168.1.76`, Karaoke `192.168.1.75`.
- One provider-wide H5 compatibility stream server.
- Native play, pause, stop, volume and mute.
- Music Assistant Flow Mode requested from the outset.
- Proven `/single/` probe and `/flow/` long-request split retained so one H5 stream may continue across album track boundaries.

## Compatibility

- The production Home Assistant Green currently runs Music Assistant 2.10.15.
- This branch targets the newer `PlayerProtocol` development API and is intended for the separate Music Assistant DEV SERVER, not the production 2.10.15 app.
- Do not stop or replace production Music Assistant until this provider has loaded and passed its tests in the separate dev environment.

## First acceptance tests

1. Provider loads and both H5s appear.
2. Read-only state and volume are correct.
3. Finite media starts on Fridge.
4. Spotify Connect starts an album.
5. Track 2 and track 3 start without a second `LOCAL_PLAY_URL` session.
