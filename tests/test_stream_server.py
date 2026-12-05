"""The H5 compatibility HTTP server, exercised over real sockets with a fake upstream."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from lg_musicflow.stream import (
    FLOW_STREAM_BYTES,
    LIVE_PROBE_CACHE_BYTES,
    LGMusicFlowStreamManager,
    StreamKind,
    UnsupportedStreamFormatError,
)

MA = "http://127.0.0.1:8097"
FLOW_URL = f"{MA}/flow/sess/queue/item/lg_musicflow_aabbcc000001.mp3"
SINGLE_URL = f"{MA}/single/sess/queue/item/lg_musicflow_aabbcc000001.mp3"
SOURCE_URL = f"{MA}/source/sess/spotify/lg_musicflow_aabbcc000001.mp3"
HOST = "127.0.0.1"


def pattern(size: int, seed: int = 0) -> bytes:
    return bytes((index * 7 + seed) % 251 for index in range(size))


class FakeContent:
    def __init__(self, data: bytes, endless: bool = False) -> None:
        self._data = data
        self._pos = 0
        self._endless = endless

    async def read(self, n: int = -1) -> bytes:
        await asyncio.sleep(0)
        if self._pos >= len(self._data):
            if self._endless:
                await asyncio.sleep(3600)
            return b""
        size = len(self._data) - self._pos if n < 0 else min(n, 4096)
        chunk = self._data[self._pos : self._pos + size]
        self._pos += len(chunk)
        return chunk

    async def iter_chunked(self, n: int) -> Any:
        while True:
            chunk = await self.read(n)
            if not chunk:
                return
            yield chunk


class FakeResponse:
    def __init__(self, data: bytes, status: int = 200, endless: bool = False) -> None:
        self.status = status
        self.headers = {"Content-Type": "audio/mpeg"}
        self.content_length = None if endless else len(data)
        self.content = FakeContent(data, endless)
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def release(self) -> None:
        self.closed = True


class FakeSession:
    def __init__(self, sources: dict[str, bytes], endless: bool = False) -> None:
        self.sources = sources
        self.endless = endless
        self.requests: list[str] = []
        self.responses: list[FakeResponse] = []
        self.closed = False

    async def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.requests.append(url)
        response = FakeResponse(self.sources[url], endless=self.endless)
        self.responses.append(response)
        return response


async def request(
    port: int,
    target: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    read_body: int | None = None,
    version: str = "HTTP/1.1",
    connection: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Send one request and return status, headers and (up to read_body bytes of) body."""
    reader, writer = connection or await asyncio.open_connection(HOST, port)
    lines = [f"{method} {target} {version}", f"Host: {HOST}"]
    lines += [f"{key}: {value}" for key, value in (headers or {}).items()]
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
    await writer.drain()
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
    status_line, *header_lines = head.decode("latin-1").split("\r\n")
    status = int(status_line.split(" ")[1])
    response_headers = {
        key.lower(): value.strip()
        for line in header_lines
        if ":" in line
        for key, value in [line.split(":", 1)]
    }
    length = int(response_headers.get("content-length", "0"))
    to_read = 0 if method == "HEAD" else length if read_body is None else min(length, read_body)
    body = await asyncio.wait_for(reader.readexactly(to_read), 5) if to_read else b""
    if connection is None:
        writer.close()
    return status, response_headers, body


def path_of(url: str) -> str:
    return "/" + url.split("/", 3)[3]


async def start(session: FakeSession) -> LGMusicFlowStreamManager:
    manager = LGMusicFlowStreamManager(port=0, session=session)  # type: ignore[arg-type]
    await manager.async_start()
    return manager


async def test_flow_probe_split_and_long_request() -> None:
    flow_data, single_data = pattern(400_000, 1), pattern(300_000, 2)
    session = FakeSession({FLOW_URL: flow_data, SINGLE_URL: single_data})
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(FLOW_URL, allowed_host=HOST, duration=200)
        assert prepared.kind is StreamKind.FLOW
        target = path_of(prepared.url)

        status, headers, _ = await request(manager.port, target, method="HEAD")
        assert status == 200
        assert headers["content-length"] == str(FLOW_STREAM_BYTES)
        assert headers["accept-ranges"] == "bytes"

        # short startup probes are answered from MA's /single/ endpoint
        status, headers, body = await request(
            manager.port, target, headers={"Range": "bytes=0-511"}
        )
        assert status == 206
        assert headers["content-range"] == f"bytes 0-511/{FLOW_STREAM_BYTES}"
        assert body == single_data[:512]
        status, _, body = await request(manager.port, target, headers={"Range": "bytes=45-556"})
        assert body == single_data[45:557]
        assert session.requests == [SINGLE_URL, SINGLE_URL]

        # the long playback request keeps the original /flow/ URL
        status, headers, body = await request(
            manager.port, target, headers={"Range": "bytes=45-"}, read_body=100_000
        )
        assert status == 206
        assert int(headers["content-length"]) == FLOW_STREAM_BYTES - 45
        assert body == flow_data[45:100_045]
        assert session.requests[-1] == FLOW_URL
    finally:
        await manager.async_stop()


async def test_id3_tail_probe_is_synthetic() -> None:
    session = FakeSession({FLOW_URL: pattern(1000), SINGLE_URL: pattern(1000)})
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(FLOW_URL, allowed_host=HOST)
        status, headers, body = await request(
            manager.port, path_of(prepared.url), headers={"Range": "bytes=-128"}
        )
        assert status == 206
        assert body == bytes(128)
        assert session.requests == []  # no upstream read for the tail
    finally:
        await manager.async_stop()


@pytest.mark.parametrize("header", ["bytes=-10", "bytes=500000000-", "bytes=0-1,5-9"])
async def test_dangerous_flow_ranges_get_416(header: str) -> None:
    session = FakeSession({FLOW_URL: pattern(1000), SINGLE_URL: pattern(1000)})
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(FLOW_URL, allowed_host=HOST)
        status, headers, _ = await request(
            manager.port, path_of(prepared.url), headers={"Range": header}
        )
        assert status == 416
        assert headers["content-range"] == f"bytes */{FLOW_STREAM_BYTES}"
        assert session.requests == []
    finally:
        await manager.async_stop()


async def test_keep_alive_serves_several_requests_on_one_socket() -> None:
    single_data = pattern(200_000, 3)
    session = FakeSession({FLOW_URL: pattern(1000), SINGLE_URL: single_data})
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(FLOW_URL, allowed_host=HOST)
        target = path_of(prepared.url)
        connection = await asyncio.open_connection(HOST, manager.port)
        status, headers, _ = await request(
            manager.port, target, method="HEAD", connection=connection
        )
        assert headers["connection"] == "Keep-Alive"
        _, _, body1 = await request(
            manager.port, target, headers={"Range": "bytes=0-511"}, connection=connection
        )
        _, _, body2 = await request(
            manager.port, target, headers={"Range": "bytes=0-31743"}, connection=connection
        )
        assert body1 == single_data[:512]
        assert body2 == single_data[:31744]
        connection[1].close()
    finally:
        await manager.async_stop()


async def test_request_errors() -> None:
    session = FakeSession({FLOW_URL: pattern(10), SINGLE_URL: pattern(10)})
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(FLOW_URL, allowed_host=HOST)
        target = path_of(prepared.url)
        assert (await request(manager.port, "/audio-item-x-1"))[0] == 404
        assert (await request(manager.port, target, version="HTTP/1.0"))[0] == 505
        assert (await request(manager.port, target, method="POST"))[0] == 405
        huge = {"X-Pad": "a" * 40_000}
        assert (await request(manager.port, target, method="HEAD", headers=huge))[0] == 431
    finally:
        await manager.async_stop()


async def test_other_clients_are_not_authorized() -> None:
    session = FakeSession({FLOW_URL: pattern(10), SINGLE_URL: pattern(10)})
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(FLOW_URL, allowed_host="192.168.1.20")
        status, _, _ = await request(manager.port, path_of(prepared.url), method="HEAD")
        assert status == 404
    finally:
        await manager.async_stop()


async def test_non_mp3_flow_fails_before_contacting_upstream() -> None:
    session = FakeSession({})
    manager = await start(session)
    try:
        with pytest.raises(UnsupportedStreamFormatError):
            await manager.async_prepare(FLOW_URL[:-4] + ".flac", allowed_host=HOST)
        assert session.requests == []
    finally:
        await manager.async_stop()


async def test_finite_download_ranges_and_cleanup() -> None:
    url = "http://example.com/tts/message.mp3"
    data = pattern(50_000, 5)
    session = FakeSession({url: data})
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(url, allowed_host=HOST)
        assert prepared.kind is StreamKind.FILE
        assert prepared.size == len(data)
        assert prepared.path is not None and Path(prepared.path).exists()
        status, headers, body = await request(
            manager.port, path_of(prepared.url), headers={"Range": "bytes=-10"}
        )
        assert status == 206
        assert body == data[-10:]
        await manager.async_release(prepared.object_id)
        assert not Path(prepared.path).exists()
    finally:
        await manager.async_stop()


# The H5's startup sequence for a continuous stream, as logged on hardware (v0.3.4).
H5_PROBES = [
    ("GET", "bytes=44-555"),
    ("HEAD", None),
    ("GET", "bytes=0-31743"),
    ("GET", f"bytes={FLOW_STREAM_BYTES - 128}-{FLOW_STREAM_BYTES - 1}"),
    ("GET", "bytes=0-511"),
    ("GET", "bytes=44-555"),
    ("GET", "bytes=0-131583"),
    ("HEAD", None),
]


async def test_live_source_answers_the_h5_startup_from_one_connection() -> None:
    data = pattern(LIVE_PROBE_CACHE_BYTES + 400_000, 9)
    session = FakeSession({SOURCE_URL: data})
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(SOURCE_URL, allowed_host=HOST)
        assert prepared.kind is StreamKind.LIVE
        target = path_of(prepared.url)
        for method, header in H5_PROBES:
            headers = {"Range": header} if header else None
            status, _, body = await request(manager.port, target, method=method, headers=headers)
            assert status == (200 if method == "HEAD" else 206)
            if header == f"bytes={FLOW_STREAM_BYTES - 128}-{FLOW_STREAM_BYTES - 1}":
                assert body == bytes(128)
            elif header:
                first, last = (int(part) for part in header[6:].split("-"))
                assert body == data[first : last + 1]
        status, _, body = await request(
            manager.port, target, headers={"Range": "bytes=44-"}, read_body=500_000
        )
        assert status == 206
        # cached probe bytes and the continuation of the same connection line up
        assert body == data[44:500_044]
        # every GET of a /source/ URL claims the live session: only one may reach MA
        assert session.requests == [SOURCE_URL]
    finally:
        await manager.async_stop()


async def test_radio_is_served_as_a_live_stream() -> None:
    radio = f"{MA}/single/sess/queue/pos/3/player.mp3"
    data = pattern(LIVE_PROBE_CACHE_BYTES + 50_000, 2)
    session = FakeSession({radio: data})
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(radio, allowed_host=HOST, duration=0)
        assert prepared.kind is StreamKind.LIVE
        _, _, body = await request(manager.port, path_of(prepared.url), read_body=1000)
        assert body == data[:1000]
    finally:
        await manager.async_stop()


async def test_live_reconnect_opens_a_fresh_connection() -> None:
    data = pattern(LIVE_PROBE_CACHE_BYTES + 100_000, 4)
    session = FakeSession({SOURCE_URL: data})
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(SOURCE_URL, allowed_host=HOST)
        target = path_of(prepared.url)
        await request(manager.port, target, read_body=1000)
        status, _, body = await request(manager.port, target, read_body=1000)
        assert status == 200
        assert body == data[:1000]
        assert len(session.requests) == 2
    finally:
        await manager.async_stop()


async def test_releasing_a_live_object_closes_its_upstream() -> None:
    session = FakeSession({SOURCE_URL: pattern(LIVE_PROBE_CACHE_BYTES)})
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(SOURCE_URL, allowed_host=HOST)
        await request(manager.port, path_of(prepared.url), headers={"Range": "bytes=0-511"})
        assert not session.responses[0].closed
        await manager.async_release(prepared.object_id)
        assert session.responses[0].closed
    finally:
        await manager.async_stop()


async def test_universal_group_stream_answers_the_h5_startup_from_one_connection() -> None:
    # each GET of a /ugp/ URL subscribes afresh at the live position: one may reach MA
    url = f"{MA}/ugp/ugp_group1.mp3?player_id=pld16e4e2dec74"
    data = pattern(LIVE_PROBE_CACHE_BYTES + 200_000, 6)
    session = FakeSession({url: data})
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(url, allowed_host=HOST)
        assert prepared.kind is StreamKind.LIVE
        target = path_of(prepared.url)
        for method, header in H5_PROBES:
            headers = {"Range": header} if header else None
            await request(manager.port, target, method=method, headers=headers)
        _, _, body = await request(
            manager.port, target, headers={"Range": "bytes=44-"}, read_body=300_000
        )
        assert body == data[44:300_044]
        assert session.requests == [url]
    finally:
        await manager.async_stop()


async def test_release_ends_an_active_connection() -> None:
    session = FakeSession({FLOW_URL: pattern(10_000), SINGLE_URL: pattern(10)}, endless=True)
    manager = await start(session)
    try:
        prepared = await manager.async_prepare(FLOW_URL, allowed_host=HOST)
        reader, writer = await asyncio.open_connection(HOST, manager.port)
        writer.write(f"GET {path_of(prepared.url)} HTTP/1.1\r\nRange: bytes=45-\r\n\r\n".encode())
        await writer.drain()
        await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
        await asyncio.wait_for(reader.readexactly(10_000 - 45), 5)
        await manager.async_release(prepared.object_id)
        # the speaker's connection is closed instead of hanging on the stalled upstream
        assert await asyncio.wait_for(reader.read(), 5) == b""
        writer.close()
    finally:
        await manager.async_stop()


async def test_prepare_releases_the_previous_object_of_the_speaker() -> None:
    session = FakeSession({FLOW_URL: pattern(10), SINGLE_URL: pattern(10)})
    manager = await start(session)
    try:
        first = await manager.async_prepare(FLOW_URL, allowed_host=HOST)
        second = await manager.async_prepare(FLOW_URL, allowed_host=HOST)
        assert manager.get(first.object_id) is None
        assert manager.get(second.object_id) is second
        assert (await request(manager.port, path_of(first.url), method="HEAD"))[0] == 404
    finally:
        await manager.async_stop()


async def _stop_during_reconnects(errors: list[dict[str, Any]]) -> int:
    session = FakeSession({FLOW_URL: pattern(10_000), SINGLE_URL: pattern(10)}, endless=True)
    manager = await start(session)
    port = manager.port
    prepared = await manager.async_prepare(FLOW_URL, allowed_host=HOST)
    target = path_of(prepared.url)

    reader, writer = await asyncio.open_connection(HOST, port)
    writer.write(f"GET {target} HTTP/1.1\r\nRange: bytes=44-\r\n\r\n".encode())
    await writer.drain()
    await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)

    async def reconnect_repeatedly() -> None:
        for _ in range(200):
            try:
                _, w = await asyncio.open_connection(HOST, port)
                w.write(f"HEAD {target} HTTP/1.1\r\n\r\n".encode())
                w.close()
            except OSError:
                pass  # refused once the server has stopped
            await asyncio.sleep(0)

    hammer = asyncio.create_task(reconnect_repeatedly())
    await asyncio.sleep(0.01)
    await manager.async_stop()
    await hammer
    # the streaming speaker was disconnected (end of stream), not left hanging
    await asyncio.wait_for(reader.read(), 5)
    assert reader.at_eof()
    writer.close()
    await asyncio.sleep(0.05)
    return port


async def test_stopping_while_a_speaker_reconnects_raises_nothing() -> None:
    """A provider reload stops the server while a speaker streams and reconnects."""
    loop = asyncio.get_running_loop()
    errors: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda _loop, context: errors.append(context))
    for _ in range(5):
        port = await _stop_during_reconnects(errors)
        assert errors == [], errors
    # the port is free again at once, as a provider reload needs
    session = FakeSession({})
    again = LGMusicFlowStreamManager(port=port, session=session)  # type: ignore[arg-type]
    await again.async_start()
    await again.async_stop()
