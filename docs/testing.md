# Testing

## Automated tests

The tests run in two modes:

- **Inside the Music Assistant DEV environment** (Python 3.14): against the real
  `music_assistant` packages, including a test that boots a real server and loads this
  provider (`tests/test_ma_load.py`).
- **Anywhere else** (Python 3.12+): `tests/conftest.py` installs small stand-ins for the
  Music Assistant classes (`tests/ma_stubs.py`, mirroring 2.11.0.dev2026120303) so the
  provider's own logic is still tested. The real-server tests are skipped.

### Running them in the DEV app container

From the Advanced SSH & Web Terminal (protection mode off), with the repository checked out
under `/config/music-assistant-lg-musicflow`:

```bash
C=$(docker ps --format '{{.Names}}' | grep -i music | grep -i dev)
docker exec "$C" rm -rf /tmp/lgmf
docker cp /config/music-assistant-lg-musicflow "$C":/tmp/lgmf
docker exec "$C" sh -c 'cd /tmp/lgmf \
  && /app/venv/bin/python -m pip install -q pytest pytest-asyncio ruff \
  && /app/venv/bin/python -m pytest -q \
  && /app/venv/bin/python -m ruff check . \
  && /app/venv/bin/python -m ruff format --check . \
  && /app/venv/bin/python -m compileall -q lg_musicflow'
```

If the venv has no `pip`, use `uv pip install --python /app/venv/bin/python ...` instead.
`ruff format --check` lists files whose layout differs from ruff's formatter; run
`ruff format .` to apply it and run the tests again. Packages installed this way disappear
when the DEV app restarts.

## Hardware acceptance (DEV server)

Keep production Music Assistant separate. Set the DEV app's log level to `debug`, and the
provider's own log level to debug in its settings to see the HTTP and `PLAY_INFO` traces.

1. **Load.** Push the repository to GitHub and restart the DEV app (it fetches the provider
   on every restart). Expect no traceback, and in the log
   `LG Music Flow stream server listening on port 8193`.
2. **Setup.** Add the provider with `192.168.1.20,192.168.1.21` and port `8193`. A hostname
   or IPv6 address must be refused with a clear message.
3. **Registration.** Expect `Registering LG Music Flow <name> (NP8540, <ip>, <mac>)` for
   each speaker and one player each in Music Assistant, with no `requires_flow_mode`
   deprecation warning. Where linking works, the native protocol joins the existing DLNA
   player of the same H5 rather than creating a duplicate. Switch one speaker off and
   restart: the other must still register, the offline one must not appear as an IP-named
   player, and it must register by itself after it is switched on.
4. **Controls.** Volume up/down and mute from Music Assistant; confirm on the speaker and
   that the slider follows changes made in the LG app within about 5 seconds.
5. **Single track.** Play one track on Speaker A. Expect `Playing flow object ... on Speaker A`,
   then (debug) H5 requests on port 8193 progressing from `HEAD` through the short ranges
   to the long `bytes=45-` request, and audio.
6. **Buffering.** While the speaker buffers (`PLAY_INFO` `playing: 4`), Music Assistant must
   show playing, not stop or skip.
6b. **Pause.** Pause for 5 seconds, resume; then pause for 2 minutes, resume. Both must
   resume at the same position after a few seconds (a new `Playing flow object` line is
   expected: resuming restarts the stream), with the queue shown as paused meanwhile.
7. **Three tracks.** Play a queue and let track 1 → 2 → 3 play out naturally. Music
   Assistant's title and progress must follow, and the log must show no new
   `Playing ... object` (no second `LOCAL_PLAY_URL`) at the boundaries. Do not record
   multi-track success until this passes.
8a. **Volume source.** In a debug log, check which reply carries the volume: the
   `SETTING_INFO` lines or `info.vol` in the `PRODUCT_INFO` lines. Straight after a
   restart, Music Assistant's sliders must show the speakers' volumes without one being
   set first.
8. **Units check.** In the debug `PLAY_INFO` lines, confirm `position` counts seconds and
   that `vol` matches the speaker's volume scale (0-100 expected).
8b. **Native group.** In Music Assistant, group Speaker B with Speaker A as leader. Expect `Native LG group of Speaker A: Speaker B`,
   green LEDs, and one player showing both. Play a queue: audio from both
   speakers, in sync, with one `Playing flow object` line (on the leader). Then ungroup
   Speaker B: both LEDs return to normal and both play independently again. Also check
   what Music Assistant shows when the group is formed from the LG app, if available.
8c. **Universal Group.** Create a Universal Group with an LG speaker and a speaker of
   another brand. Play to it: a `live` object on the LG speaker with exactly one
   `Got GET request to /ugp/...`, audio on both (the LG a few seconds behind).
9. **Spotify Connect.** In the Spotify app pick the speaker's "Music Assistant | ..."
   device. Expect `Playing live object ... on <player>`, then exactly ONE
   `Got GET request to /source/...` line from Music Assistant (the speaker's probes are
   answered from the cached first bytes), then audio, a few seconds behind the app. Then
   check: skip a track and pause/resume from the Spotify app, change volume from the app,
   and switch the app to another device and back. A second `/source/` GET is expected only
   on a reconnect or restart.
9b. **Radio.** Play an internet radio station from Music Assistant: also a `live` object.
10. **Format failure.** Not reachable from the UI with MP3 forced. A non-MP3 Flow stream
    would fail at once with `Unplayable media`, never with a 180-second download.
