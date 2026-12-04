"""Stream URL classification and range handling."""

from __future__ import annotations

import time

import pytest

from lg_musicflow.stream import (
    FLOW_STREAM_BYTES,
    ID3V1_TAG_BYTES,
    LGMusicFlowStreamError,
    LGMusicFlowStreamManager,
    PreparedStream,
    StreamKind,
    UnsupportedStreamFormatError,
    classify_stream_url,
    finite_stream_url,
)

BASE = "http://192.168.1.10:8097"
FLOW = f"{BASE}/flow/sess/queue/item/lg_musicflow_aabbcc000001.mp3"
parse_range = LGMusicFlowStreamManager._parse_range
range_allowed = LGMusicFlowStreamManager._range_allowed


def test_finite_stream_url() -> None:
    assert finite_stream_url(FLOW) == f"{BASE}/single/sess/queue/item/lg_musicflow_aabbcc000001.mp3"
    # only the first /flow/ segment of the path changes; the query is kept
    assert finite_stream_url(f"{BASE}/flow/a/flow/b.mp3?x=/flow/") == (
        f"{BASE}/single/a/flow/b.mp3?x=/flow/"
    )
    assert finite_stream_url(f"{BASE}/single/a/b.mp3") == f"{BASE}/single/a/b.mp3"


@pytest.mark.parametrize(
    ("url", "duration", "kind"),
    [
        (FLOW, 0, StreamKind.FLOW),
        (FLOW, 200, StreamKind.FLOW),
        (f"{BASE}/single/sess/queue/item/player.mp3", 200, StreamKind.ESTIMATED),
        (f"{BASE}/source/sess/spotify/player.mp3", 0, StreamKind.LIVE),  # Spotify Connect
        (f"{BASE}/source/sess/spotify/player.mp3", 200, StreamKind.LIVE),
        (f"{BASE}/single/sess/queue/pos/3/player.mp3", 0, StreamKind.LIVE),  # radio
        (f"{BASE}/announcement/player.mp3", 0, StreamKind.FILE),
        ("https://example.com/tts/message.mp3", 0, StreamKind.FILE),
    ],
)
def test_classify(url: str, duration: int, kind: StreamKind) -> None:
    assert classify_stream_url(url, duration) is kind


@pytest.mark.parametrize(
    "url",
    [
        f"{BASE}/flow/sess/queue/item/player.flac",
        f"{BASE}/flow/sess/queue/item/player.wav",
    ],
)
def test_non_mp3_flow_streams_fail_fast(url: str) -> None:
    with pytest.raises(UnsupportedStreamFormatError, match="not MP3"):
        classify_stream_url(url)


def test_universal_group_streams_are_not_supported_yet() -> None:
    with pytest.raises(UnsupportedStreamFormatError, match="Universal Group"):
        classify_stream_url(f"{BASE}/ugp/ugp_group1.mp3")


def test_non_mp3_live_streams_fail_fast() -> None:
    with pytest.raises(UnsupportedStreamFormatError, match="not MP3"):
        classify_stream_url(f"{BASE}/source/sess/spotify/player.flac")


def test_non_http_rejected() -> None:
    with pytest.raises(LGMusicFlowStreamError):
        classify_stream_url("library://track/1")


SIZE = 1000


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, (0, SIZE - 1, False)),
        ("bytes=0-511", (0, 511, True)),
        ("bytes=45-556", (45, 556, True)),
        ("bytes=45-", (45, SIZE - 1, True)),
        ("bytes=-128", (SIZE - 128, SIZE - 1, True)),
        ("bytes=900-5000", (900, SIZE - 1, True)),
        ("bytes=0-1,5-6", None),
        ("items=0-1", None),
        ("bytes=5", None),
        ("bytes=-", None),
        ("bytes=-0", None),
        ("bytes=x-1", None),
        ("bytes=10-5", None),
        ("bytes=1000-", None),
    ],
)
def test_parse_range(header: str | None, expected: tuple[int, int, bool] | None) -> None:
    assert parse_range(header, SIZE) == expected


def _entry(kind: StreamKind, size: int) -> PreparedStream:
    return PreparedStream(
        object_id="1",
        url="http://x/audio-item",
        path=None,
        upstream_url="http://ma/flow/x.mp3",
        probe_url=None,
        is_flow=kind is StreamKind.FLOW,
        content_type="audio/mpeg",
        size=size,
        allowed_host="192.168.1.20",
        expires_at=time.monotonic() + 60,
        kind=kind,
    )


@pytest.mark.parametrize(
    ("header", "allowed"),
    [
        (None, True),  # long playback request without a range
        ("bytes=0-511", True),
        ("bytes=45-556", True),
        ("bytes=0-31743", True),
        ("bytes=0-131583", True),
        ("bytes=45-", True),
        ("bytes=-128", True),  # the empty ID3v1 tail probe
        (f"bytes={FLOW_STREAM_BYTES - ID3V1_TAG_BYTES}-", True),
        ("bytes=-10", False),  # would mean skipping ~2 GiB of live audio
        ("bytes=-129", False),
        ("bytes=500000000-", False),  # reconnect far into the stream
        ("bytes=2147483000-2147483100", False),
    ],
)
@pytest.mark.parametrize("kind", [StreamKind.FLOW, StreamKind.LIVE])
def test_synthetic_ranges(kind: StreamKind, header: str | None, allowed: bool) -> None:
    entry = _entry(kind, FLOW_STREAM_BYTES)
    parsed = parse_range(header, entry.size)
    assert parsed is not None
    assert range_allowed(entry, *parsed) is allowed


def test_finite_objects_accept_any_valid_range() -> None:
    entry = _entry(StreamKind.FILE, 10_000_000)
    for header in ("bytes=-10", "bytes=9000000-", "bytes=5-6"):
        parsed = parse_range(header, entry.size)
        assert parsed is not None
        assert range_allowed(entry, *parsed)
