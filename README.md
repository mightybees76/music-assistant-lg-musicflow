# LG Music Flow for Music Assistant

Community player provider that makes legacy **LG Music Flow** speakers (developed against
two H5 / NP8540 units) native Music Assistant players, controlled over the speakers' own
encrypted protocol instead of through Home Assistant or DLNA.

> **Status: alpha (v0.6.1).** Requires Music Assistant 2.11 or later (Python 3.14).
> Developed and tested on hardware against the 2.11 nightly; CI also runs the tests in the
> beta (and, from its release, stable 2.11) server images.

## Acknowledgements

This provider builds directly on
[LG MusicFlow (Legacy) for Home Assistant](https://github.com/sidprax/ha-lg-musicflow),
created and maintained by [sidprax](https://github.com/sidprax). The encrypted controller
protocol, speaker commands and state parsing, the `LOCAL_PLAY_URL` playback sequence, the
H5-compatible HTTP range server and the Flow Mode `/single/` + `/flow/` workaround are
adapted from that project (MIT). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## How it works

```text
Music Assistant queue / Spotify Connect / radio
                 |
   LG Music Flow provider (one native protocol per speaker)
                 |
   one provider-wide H5 compatibility HTTP server (default port 8193)
                 |
   LG native control protocol (TCP 9741)  ->  LG Music Flow speaker
```

- Each speaker gets one native protocol, identified by its Wi-Fi MAC address, so the
  player survives IP changes and Music Assistant can link it with the speaker's DLNA
  renderer.
- The H5 cannot play Music Assistant's stream URLs directly. The provider hands it a URL on
  its own compatibility server, which answers the H5's HEAD and byte-range probes the way
  it expects.
- Queues play in Flow Mode: one continuous MP3 stream. The H5's short startup probes are
  served from Music Assistant's `/single/` URL for the first track, while the long playback
  request keeps the continuous `/flow/` URL, so tracks follow each other without a new
  `LOCAL_PLAY_URL`.
- Only MP3 is offered to Music Assistant.

## Installation

Once listed in the Music Assistant **community catalog**: an administrator enables the
community catalog in the Marketplace of the server and installs **LG Music Flow** from
it. Then add the provider as below.

For development, a Music Assistant server in development mode (such as the Music
Assistant DEV app) loads this repository's `lg_musicflow` folder directly.

The Music Assistant project does not review, test or support community providers: for
help, open an issue in this repository.

## Setup

1. Give each speaker a fixed IPv4 address in your router.
2. Add the provider in Music Assistant and enter the speaker addresses, comma-separated
   (for example `192.168.1.20,192.168.1.21`), and the compatibility stream port (default
   `8193`; it must be free on the Music Assistant host).
3. Each reachable speaker appears as a player. If Music Assistant already discovered the
   speaker over DLNA or Chromecast, the native protocol joins that player. Do not disable
   that player: Music Assistant then keeps the native protocol out too (the provider logs a
   warning saying so). To stop DLNA or Chromecast being used, switch off just that output in
   the player's settings.
4. A speaker that is off is registered once it answers (retried with back-off, up to every five minutes).

To change the addresses later, run the provider's setup again (reconfigure).

**Soundbar owners:** LG soundbars stay awake while they are polled. Turn on **Pause polling
when idle (soundbars)** in the setup to stop polling while a speaker is idle, so it can go
to standby. Changes made with the LG app or remote then show in Music Assistant only after
the next command from it. Music Flow speakers (H3, H4, H5, H7) do not need this option.

## Supported

- Queue playback in Flow Mode, with track progress and transitions tracked by Music
  Assistant from the speaker's position report.
- Play, stop, seek, volume (0-100) and mute.
- Pause, as Music Assistant's stop-and-resume: the queue shows as paused and resumes from
  the same position a few seconds after you press play. The H5 drops its stream when it
  pauses, so a true pause is not possible.
- Finite media such as announcements and TTS files (downloaded and cached, up to 256 MiB).
- **Spotify Connect and radio (new in 0.4.0, being tested).** Music Assistant delivers these
  as live streams with no finite counterpart for the H5's startup probes, and every new
  request for a Spotify Connect stream claims the Spotify session again. The provider opens
  one upstream connection, answers the probes from its first 256 KiB and hands the same
  connection to the speaker's playback request. Audio runs a few seconds behind the Spotify
  app's own timeline.

## Grouping

**Native LG groups (in sync).** Group LG speakers in Music Assistant as you would any
players. The provider forms an LG multiroom group with the commands of the official app
(`GROUP_SET` to the members, then the leader; `GROUP_DESTROY` to dissolve), and LG keeps
the speakers in sync: Music Assistant streams to the leader only. Groups made with the LG
app are picked up within about a minute, and before every playback the provider checks
the speakers' groups and, if they differ from Music Assistant's (for example the master
and member swapped), re-forms the group with the speaker Music Assistant plays to as
master. Music Assistant cannot add a sync group to a
Universal Group (its member list leaves out group players).

Music Assistant's group volume keeps the speakers' balance: each scales from its own level.
Turn on **Equalise volumes when a group forms** in the setup to set every speaker of a
native group to the lowest of their volumes once per group: when Music Assistant forms it
or another speaker joins, or at the group's first playback since the provider saw it (LG
groups survive restarts, and may be formed with the LG app). Pausing and resuming do not
equalise again, so a speaker you adjust keeps its level until the group changes. It is off by default, because speakers in different
rooms may be balanced on purpose.

**Universal Groups (not in sync).** An LG speaker, or a native LG group, can be a member of
a Music Assistant Universal Group together with speakers of other brands. Every member
plays the same audio but with its own delay: the H5 starts a few seconds after most other
speakers, so use this between rooms rather than within one.

## Known limitations


- **Native groups are plain multiroom groups**: every speaker plays the same audio. A
  left/right stereo pair is not supported (the LG app's stereo setting has not been
  captured). Volume stays per speaker.
- Groups of three or more speakers use a group definition that has not been seen from the
  LG app (only two-speaker groups were captured and tested).
- **IPv4 addresses only**, no hostnames or IPv6: the stream server authorizes each speaker
  by its IPv4 address.
- **No resume at an offset in a continuous stream.** A speaker reconnecting to a Flow or
  live stream far into it cannot be served from that position; it receives `416 Range Not
  Satisfiable` and playback must be restarted from Music Assistant. Range requests starting
  more than 1 MiB into a continuous stream are refused the same way, apart from the exact
  128-byte ID3v1 tail probe.
- Pausing with the LG app or the speaker's own button leaves Music Assistant with a
  dropped stream; it stops the queue, and playback has to be resumed from Music Assistant.
- Removing an address from the setup does not remove its player; remove it in Music
  Assistant's player settings.

## Assumptions to confirm on hardware

- `PLAY_INFO.position` is in seconds (as the working Home Assistant integration treats it).
- The native volume scale is 0-100 (`NATIVE_VOLUME_MAX` in `constants.py` if not).
- `PRODUCT_INFO` is sent unchanged from the working integration, including its fixed
  `day`/`hour`/`min` fields. It is sent only while reading a speaker's identity, never from
  the regular poll.

## Development

CI (`.github/workflows/ci.yml`) runs the tests inside the official Music Assistant server
images, ruff, and the community catalog's own install-and-load checks. See
[docs/testing.md](docs/testing.md) for hardware testing and [RELEASING.md](RELEASING.md)
for releases and the catalog. Licensed under the Apache License 2.0 (`LICENSE`);
adapted upstream code remains under its MIT licence (`LICENSES/`). Maintained by
`mightybees76`.
