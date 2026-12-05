"""H5-compatible HTTP streaming server for legacy LG Music Flow speakers."""

# Adapted from sidprax/ha-lg-musicflow (MIT); see THIRD_PARTY_NOTICES.md.
#
# The HTTP contract (persistent HTTP/1.1, Keep-Alive, HEAD, single byte ranges, 206/416,
# finite caching, the Music Assistant /flow/ -> /single/ probe split, the synthetic
# 2,147,483,647-byte Flow size and the empty ID3v1 tail) is the one proven with the
# locally modified Home Assistant integration. Changes for this provider:
# - no Home Assistant dependency (the aiohttp session is passed in);
# - a Flow URL that is not MP3 is rejected instead of being downloaded;
# - ranges on a synthetic Flow object that would mean discarding large amounts of the
#   live stream are answered with 416 instead of hanging;
# - upstream reads have a read timeout, request logs are DEBUG, oversized headers get 431;
# - releasing an object also ends the HTTP connections that still serve it;
# - connections are accepted by the manager's own task instead of an asyncio Server,
#   whose closing during an accept fails inside asyncio (seen on provider reloads);
# - live streams (Music Assistant /source/ streams such as Spotify Connect, /ugp/
#   Universal Group streams, and radio /single/ streams without a duration) are served
#   from ONE upstream connection whose first bytes are cached to answer the speaker's
#   startup probes, then handed to its playback request: every GET of a /source/ URL
#   claims the live session again, and every GET of a /ugp/ URL subscribes afresh at the
#   live position, so probes must not reach Music Assistant one by one.

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import mimetypes
import os
import re
import secrets
import socket
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlsplit, urlunsplit

import aiohttp

_LOGGER = logging.getLogger(__name__)

STREAM_PORT = 8193
STREAM_TTL_SECONDS = 15 * 60
FLOW_STREAM_TTL_SECONDS = 24 * 60 * 60
# Largest signed 32-bit length: long enough for ~14.9 hours at 320 kbit/s,
# while remaining compatible with legacy players that use signed byte counts.
FLOW_STREAM_BYTES = (1 << 31) - 1
MAX_STREAM_BYTES = 256 * 1024 * 1024
DOWNLOAD_TIMEOUT_SECONDS = 180
REQUEST_HEADER_LIMIT = 32 * 1024
# Music Assistant encodes MP3 at 320 kbit/s (DEFAULT_MP3_BIT_RATE in its ffmpeg helper).
MP3_BYTES_PER_SECOND = 320_000 // 8
ID3V1_TAG_BYTES = 128
# Requests up to this length on a Flow object are startup probes served from /single/.
PROBE_MAX_BYTES = 256 * 1024
# Ranges on a synthetic object must start within this offset; the observed H5 requests
# start at 0 or 45. Anything further in would mean skipping live audio (or, for a
# reconnect, restarting the stream at a position that cannot be honoured): 416.
SYNTHETIC_MAX_START = 1024 * 1024
# Read timeout for upstream Music Assistant streams. Reading is paused (and this timer
# with it) while the speaker itself is paused and stops consuming.
UPSTREAM_READ_TIMEOUT = 45.0
CHUNK_BYTES = 128 * 1024
# Live streams: bytes of the shared upstream connection cached for the speaker's probes
# (the largest observed probe is bytes=0-131583).
LIVE_PROBE_CACHE_BYTES = 256 * 1024
_MEDIA_PATH = re.compile(r"^/audio-item-([0-9a-f-]{36})-(\d+)$", re.IGNORECASE)


class LGMusicFlowStreamError(RuntimeError):
    """Raised when a stream cannot be prepared or served."""


class UnsupportedStreamFormatError(LGMusicFlowStreamError):
    """Raised when a stream cannot be played by this provider (not MP3, or a live stream)."""


class StreamKind(StrEnum):
    """How a prepared object is served."""

    FILE = "file"  # downloaded and cached completely
    ESTIMATED = "estimated"  # MA /single/ MP3 with a size estimated from its duration
    FLOW = "flow"  # MA queue Flow Mode stream (the proven /flow/ + /single/ split)
    LIVE = "live"  # MA live source, Universal Group or radio: one shared connection


def finite_stream_url(url: str) -> str:
    """Resolve a Music Assistant queue-flow URL to its current finite item."""
    parsed = urlsplit(url)
    if "/flow/" not in parsed.path:
        return url
    return urlunsplit(parsed._replace(path=parsed.path.replace("/flow/", "/single/", 1)))


def classify_stream_url(url: str, duration: int = 0) -> StreamKind:
    """
    Return how an upstream URL is served to the speaker.

    :param url: The resolved Music Assistant (or other) HTTP(S) URL.
    :param duration: The known duration in seconds, 0 when unknown.
    :raises LGMusicFlowStreamError: The URL is not HTTP(S).
    :raises UnsupportedStreamFormatError: A Flow or live stream is not MP3.
    """
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise LGMusicFlowStreamError("Media URL must be HTTP or HTTPS")
    path = parsed.path
    is_mp3 = path.casefold().endswith(".mp3")
    if "/flow/" in path:
        if not is_mp3:
            raise UnsupportedStreamFormatError(
                "Music Assistant Flow stream is not MP3; the LG Music Flow provider only "
                f"supports MP3 Flow streams (got {Path(path).suffix or 'no extension'})"
            )
        return StreamKind.FLOW
    if (
        path.startswith(("/source/", "/ugp/"))
        or (path.startswith("/single/") and duration <= 0)
    ):
        # a live stream: no finite counterpart for the probes, and a download never ends
        if not is_mp3:
            raise UnsupportedStreamFormatError(
                "Music Assistant live stream is not MP3; the LG Music Flow provider only "
                f"supports MP3 live streams (got {Path(path).suffix or 'no extension'})"
            )
        return StreamKind.LIVE
    if path.startswith("/single/") and is_mp3:
        return StreamKind.ESTIMATED
    return StreamKind.FILE


@dataclass(slots=True)
class PreparedStream:
    """A stream object prepared for one speaker."""

    object_id: str
    url: str
    path: Path | None
    upstream_url: str | None
    probe_url: str | None
    is_flow: bool
    content_type: str
    size: int
    allowed_host: str
    expires_at: float
    kind: StreamKind = StreamKind.FILE
    live: _LiveSource | None = field(default=None, repr=False)

    @property
    def synthetic(self) -> bool:
        """Return whether the size is synthetic (a continuous stream)."""
        return self.kind in (StreamKind.FLOW, StreamKind.LIVE)


SessionGetter = Callable[[], Awaitable[aiohttp.ClientSession]]


class _LiveSource:
    """
    One shared upstream connection for a live stream.

    The speaker's short probes are answered from the first bytes of a single connection,
    which is then handed over to its long playback request. A later long request (for
    example a reconnect) opens a fresh connection, which claims the live session again.
    """

    def __init__(self, get_session: SessionGetter, url: str) -> None:
        self._get_session = get_session
        self.url = url
        self.prefix = bytearray()
        self._response: aiohttp.ClientResponse | None = None
        self._eof = False
        self._handed_over = False
        self._lock = asyncio.Lock()
        self.connections_opened = 0

    async def _open(self) -> aiohttp.ClientResponse:
        session = await self._get_session()
        self.connections_opened += 1
        response = await session.get(
            self.url,
            allow_redirects=True,
            timeout=aiohttp.ClientTimeout(total=None, connect=10, sock_read=UPSTREAM_READ_TIMEOUT),
        )
        if response.status >= 400:
            response.close()
            raise LGMusicFlowStreamError(f"Upstream media returned HTTP {response.status}")
        return response

    async def _fill(self, upto: int) -> None:
        """Read the shared connection until the cache holds `upto` bytes (lock held)."""
        upto = min(upto, LIVE_PROBE_CACHE_BYTES)
        if self._handed_over or self._eof or len(self.prefix) >= upto:
            return
        if self._response is None:
            self._response = await self._open()
        while len(self.prefix) < upto:
            chunk = await self._response.content.read(upto - len(self.prefix))
            if not chunk:
                self._eof = True
                return
            self.prefix.extend(chunk)

    async def send_range(self, writer: asyncio.StreamWriter, start: int, length: int) -> None:
        """Write `length` bytes starting at `start` to the speaker."""
        end = start + length
        response: aiohttp.ClientResponse | None = None
        fresh = False
        async with self._lock:
            await self._fill(end)
            if end <= len(self.prefix):
                data = bytes(self.prefix[start:end])
            elif not self._handed_over and not self._eof:
                # the long request takes the shared connection over after the cache
                data = bytes(self.prefix[start:])
                response, self._response = self._response, None
                self._handed_over = True
            elif self._eof:
                data = bytes(self.prefix[start:end])
            else:
                data = b""
                fresh = True
        if data:
            writer.write(data)
            await writer.drain()
        remaining = length - len(data)
        if not remaining or (response is None and not fresh):
            return
        skip = max(0, start - len(self.prefix)) if response is not None else start
        if fresh:
            _LOGGER.debug("Opening a fresh live upstream connection for %s", self.url)
            response = await self._open()
        if response is None:
            return
        try:
            await _copy_response(response, writer, skip=skip, length=remaining)
        finally:
            response.close()

    def close(self) -> None:
        """Close the shared connection if it was never handed over."""
        if self._response is not None:
            self._response.close()
            self._response = None


async def _copy_response(
    response: aiohttp.ClientResponse,
    writer: asyncio.StreamWriter,
    *,
    skip: int,
    length: int,
) -> int:
    """Copy `length` bytes of an upstream body to the speaker after skipping `skip`."""
    remaining = length
    async for chunk in response.content.iter_chunked(CHUNK_BYTES):
        if skip:
            skipped = min(skip, len(chunk))
            chunk = chunk[skipped:]
            skip -= skipped
            if not chunk:
                continue
        if len(chunk) > remaining:
            chunk = chunk[:remaining]
        writer.write(chunk)
        await writer.drain()
        remaining -= len(chunk)
        if remaining == 0:
            break
    return remaining


class LGMusicFlowStreamManager:
    """Prepare upstream media and serve the speaker-compatible HTTP streaming contract."""

    def __init__(
        self,
        port: int = STREAM_PORT,
        *,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        """Initialize the stream manager."""
        self.port = port
        self.server_uuid = str(uuid.uuid4())
        # the listening socket and the task accepting on it (see async_start)
        self._listen_socket: socket.socket | None = None
        self._accept_task: asyncio.Task[None] | None = None
        self._connections: set[asyncio.Task[None]] = set()
        self._entries: dict[str, PreparedStream] = {}
        self._prepare_lock = asyncio.Lock()
        self._session = session
        self._owns_session = False
        # HTTP connection handlers currently serving each object
        self._serving: dict[str, set[asyncio.Task[object]]] = {}

    async def _async_get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
            self._owns_session = True
        return self._session

    async def async_start(self) -> None:
        """
        Start the dedicated raw HTTP server once.

        Connections are accepted by a task of this manager rather than by an asyncio
        Server: closing an asyncio Server while a connection is being accepted fails inside
        asyncio ("Error on transport creation for incoming connection"), which a speaker
        reconnecting during a provider reload reliably triggered.
        """
        if self._accept_task is not None:
            return
        listen_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listen_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listen_socket.bind(("0.0.0.0", self.port))  # noqa: S104 - speakers fetch on the LAN
            listen_socket.listen(100)
            listen_socket.setblocking(False)
        except OSError as err:
            listen_socket.close()
            raise LGMusicFlowStreamError(
                f"Could not bind LG Music Flow stream server on port {self.port}: {err}"
            ) from err
        if self.port == 0:
            # an ephemeral port (tests): publish the one that was bound
            self.port = int(listen_socket.getsockname()[1])
        self._listen_socket = listen_socket
        self._accept_task = asyncio.get_running_loop().create_task(
            self._async_accept_loop(listen_socket), name="lg_musicflow_stream_accept"
        )
        _LOGGER.info("LG Music Flow stream server listening on port %s", self.port)

    async def _async_accept_loop(self, listen_socket: socket.socket) -> None:
        """Accept speaker connections until stopped."""
        loop = asyncio.get_running_loop()
        while True:
            try:
                connection, _ = await loop.sock_accept(listen_socket)
            except OSError as err:
                if listen_socket.fileno() == -1:
                    return  # closed by async_stop
                _LOGGER.debug("Accepting a stream connection failed: %s", err)
                await asyncio.sleep(0.1)
                continue
            task = loop.create_task(self._async_serve_connection(connection))
            self._connections.add(task)
            task.add_done_callback(self._connections.discard)

    async def _async_serve_connection(self, connection: socket.socket) -> None:
        """Wrap an accepted socket in streams and serve it."""
        try:
            reader, writer = await asyncio.open_connection(
                sock=connection, limit=REQUEST_HEADER_LIMIT
            )
        except OSError as err:
            _LOGGER.debug("Could not open an accepted stream connection: %s", err)
            connection.close()
            return
        await self._async_handle_client(reader, writer)

    async def async_stop(self) -> None:
        """Stop accepting, end every connection and remove all cached media."""
        accept_task, self._accept_task = self._accept_task, None
        listen_socket, self._listen_socket = self._listen_socket, None
        if accept_task is not None:
            accept_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await accept_task
        if listen_socket is not None:
            # from here a reconnecting speaker is refused by the operating system
            listen_socket.close()
        connections = tuple(self._connections)
        for task in connections:
            task.cancel()
        if connections:
            await asyncio.gather(*connections, return_exceptions=True)
        for object_id in list(self._entries):
            await self.async_release(object_id)
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None
            self._owns_session = False

    async def async_prepare(
        self,
        upstream_url: str,
        *,
        allowed_host: str,
        content_type_hint: str | None = None,
        duration: int = 0,
    ) -> PreparedStream:
        """Prepare an upstream object for speaker-compatible range serving."""
        kind = classify_stream_url(upstream_url, duration)
        original_url = upstream_url
        upstream_url = finite_stream_url(upstream_url)
        parsed = urlsplit(upstream_url)
        async with self._prepare_lock:
            await self._async_cleanup_expired()
            await self._async_release_for_host(allowed_host)
            if kind is StreamKind.FLOW:
                # Keep MA's queue-level flow for the long-lived playback request.
                # Use the corresponding single-item endpoint only for the H5's small
                # startup probes, so those probes do not create competing flow readers.
                return await self._async_register_stream(
                    allowed_host=allowed_host,
                    content_type="audio/mpeg",
                    size=FLOW_STREAM_BYTES,
                    upstream_url=original_url,
                    probe_url=upstream_url,
                    is_flow=True,
                    ttl=FLOW_STREAM_TTL_SECONDS,
                    kind=kind,
                )
            if kind is StreamKind.LIVE:
                return await self._async_register_stream(
                    allowed_host=allowed_host,
                    content_type="audio/mpeg",
                    size=FLOW_STREAM_BYTES,
                    upstream_url=original_url,
                    ttl=FLOW_STREAM_TTL_SECONDS,
                    kind=kind,
                    live=_LiveSource(self._async_get_session, original_url),
                )
            if kind is StreamKind.ESTIMATED:
                return await self._async_register_stream(
                    allowed_host=allowed_host,
                    content_type="audio/mpeg",
                    size=duration * MP3_BYTES_PER_SECOND,
                    upstream_url=upstream_url,
                    kind=kind,
                )
            return await self._async_download(
                upstream_url, parsed.path, allowed_host, content_type_hint
            )

    async def _async_download(
        self,
        upstream_url: str,
        url_path: str,
        allowed_host: str,
        content_type_hint: str | None,
    ) -> PreparedStream:
        """Download and cache a finite object (prepare lock held)."""
        path: Path | None = None
        response: aiohttp.ClientResponse | None = None
        file_handle: BinaryIO | None = None
        try:
            session = await self._async_get_session()
            response = await session.get(
                upstream_url,
                allow_redirects=True,
                timeout=aiohttp.ClientTimeout(
                    total=DOWNLOAD_TIMEOUT_SECONDS,
                    connect=10,
                    sock_read=UPSTREAM_READ_TIMEOUT,
                ),
            )
            if response.status >= 400:
                raise LGMusicFlowStreamError(f"Upstream media returned HTTP {response.status}")

            advertised_size = response.content_length
            if advertised_size is not None and advertised_size > MAX_STREAM_BYTES:
                raise LGMusicFlowStreamError(
                    f"Media exceeds the {MAX_STREAM_BYTES // (1024 * 1024)} MiB limit"
                )

            suffix = Path(url_path).suffix or ".bin"
            path, file_handle = await asyncio.to_thread(self._create_temp_file, suffix)
            size = 0
            async for chunk in response.content.iter_chunked(CHUNK_BYTES):
                size += len(chunk)
                if size > MAX_STREAM_BYTES:
                    raise LGMusicFlowStreamError(
                        f"Media exceeds the {MAX_STREAM_BYTES // (1024 * 1024)} MiB limit"
                    )
                await asyncio.to_thread(file_handle.write, chunk)
            await asyncio.to_thread(file_handle.flush)
            await asyncio.to_thread(file_handle.close)
            file_handle = None
            if size == 0:
                raise LGMusicFlowStreamError("Upstream media returned an empty body")

            content_type = (
                response.headers.get("Content-Type", "").split(";", 1)[0].strip()
                or content_type_hint
                or mimetypes.guess_type(url_path)[0]
                or "application/octet-stream"
            )
            prepared = await self._async_register_stream(
                allowed_host=allowed_host,
                content_type=content_type,
                size=size,
                path=path,
                kind=StreamKind.FILE,
            )
            _LOGGER.info(
                "Prepared %s-byte LG Music Flow object %s for %s",
                size,
                prepared.object_id,
                allowed_host,
            )
            return prepared
        except (aiohttp.ClientError, TimeoutError) as err:
            raise LGMusicFlowStreamError(f"Could not download media: {err}") from err
        finally:
            if response is not None:
                response.release()
            if file_handle is not None:
                await asyncio.to_thread(file_handle.close)
            if path is not None and not any(e.path == path for e in self._entries.values()):
                await asyncio.to_thread(self._unlink, path)

    async def _async_register_stream(
        self,
        *,
        allowed_host: str,
        content_type: str,
        size: int,
        path: Path | None = None,
        upstream_url: str | None = None,
        probe_url: str | None = None,
        is_flow: bool = False,
        ttl: int = STREAM_TTL_SECONDS,
        kind: StreamKind = StreamKind.FILE,
        live: _LiveSource | None = None,
    ) -> PreparedStream:
        """Register a cached file or Music Assistant stream."""
        object_id = self._new_object_id()
        local_address = await asyncio.to_thread(self._source_address_for, allowed_host)
        media_path = f"/audio-item-{self.server_uuid}-{object_id}"
        prepared = PreparedStream(
            object_id=object_id,
            url=f"http://{local_address}:{self.port}{media_path}",
            path=path,
            upstream_url=upstream_url,
            probe_url=probe_url,
            is_flow=is_flow,
            content_type=content_type,
            size=size,
            allowed_host=allowed_host,
            expires_at=time.monotonic() + ttl,
            kind=kind,
            live=live,
        )
        self._entries[object_id] = prepared
        _LOGGER.debug("Registered %s object %s for %s", kind, object_id, allowed_host)
        return prepared

    def get(self, object_id: str) -> PreparedStream | None:
        """Return a prepared object by id."""
        return self._entries.get(object_id)

    async def async_release(self, object_id: str | None) -> None:
        """Release one prepared object and end the connections serving it."""
        if object_id is None:
            return
        entry = self._entries.pop(object_id, None)
        current = asyncio.current_task()
        for task in self._serving.pop(object_id, set()):
            if task is not current and not task.done():
                task.cancel()
        if entry is None:
            return
        if entry.live is not None:
            entry.live.close()
        if entry.path is not None:
            await asyncio.to_thread(self._unlink, entry.path)

    async def _async_release_for_host(self, host: str) -> None:
        """Release stale objects for one speaker before preparing its next track."""
        object_ids = [oid for oid, entry in self._entries.items() if entry.allowed_host == host]
        for object_id in object_ids:
            await self.async_release(object_id)

    async def _async_cleanup_expired(self) -> None:
        """Remove expired cached files."""
        now = time.monotonic()
        object_ids = [oid for oid, entry in self._entries.items() if entry.expires_at <= now]
        for object_id in object_ids:
            await self.async_release(object_id)

    def _new_object_id(self) -> str:
        """Create a path-safe, hard-to-guess numeric object ID."""
        while True:
            object_id = str(secrets.randbits(63))
            if object_id not in self._entries:
                return object_id

    @staticmethod
    def _source_address_for(host: str) -> str:
        """Determine the local interface address routed to one speaker."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((host, 9))
            return str(probe.getsockname()[0])

    @staticmethod
    def _create_temp_file(suffix: str) -> tuple[Path, BinaryIO]:
        """Create and open a temporary media file off the event loop."""
        descriptor, raw_path = tempfile.mkstemp(prefix="lg-musicflow-", suffix=suffix)
        try:
            return Path(raw_path), os.fdopen(descriptor, "wb")
        except Exception:
            os.close(descriptor)
            raise

    @staticmethod
    def _unlink(path: Path) -> None:
        """Remove a cached file if it still exists."""
        with contextlib.suppress(FileNotFoundError):
            path.unlink()

    def _entry_for_request(self, target: str, peer_host: str) -> PreparedStream | None:
        """Resolve and authorize one request path."""
        match = _MEDIA_PATH.fullmatch(urlsplit(target).path)
        if match is None or match.group(1).lower() != self.server_uuid.lower():
            return None
        entry = self._entries.get(match.group(2))
        if entry is None or entry.expires_at <= time.monotonic():
            return None
        try:
            peer = ipaddress.ip_address(peer_host)
            allowed = ipaddress.ip_address(entry.allowed_host)
        except ValueError:
            return None
        if isinstance(peer, ipaddress.IPv6Address) and peer.ipv4_mapped is not None:
            peer = peer.ipv4_mapped
        if peer != allowed:
            return None
        return entry

    def _track(self, object_id: str) -> None:
        if (task := asyncio.current_task()) is not None:
            self._serving.setdefault(object_id, set()).add(task)

    def _untrack(self, object_id: str | None) -> None:
        if object_id is None or (task := asyncio.current_task()) is None:
            return
        tasks = self._serving.get(object_id)
        if tasks is not None:
            tasks.discard(task)
            if not tasks:
                self._serving.pop(object_id, None)

    async def _async_handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Serve one or more HTTP/1.1 requests from a speaker."""
        peer = writer.get_extra_info("peername")
        peer_host = str(peer[0]) if peer else ""
        tracked: str | None = None
        try:
            while True:
                try:
                    raw_headers = await asyncio.wait_for(
                        reader.readuntil(b"\r\n\r\n"),
                        timeout=10,
                    )
                except (asyncio.IncompleteReadError, TimeoutError):
                    break
                except asyncio.LimitOverrunError:
                    await self._async_write_error(writer, 431, "Request Header Fields Too Large")
                    break
                if len(raw_headers) > REQUEST_HEADER_LIMIT:
                    await self._async_write_error(writer, 431, "Request Header Fields Too Large")
                    break

                try:
                    header_text = raw_headers.decode("latin-1")
                    lines = header_text.split("\r\n")
                    method, target, version = lines[0].split(" ", 2)
                    headers = {
                        key.strip().lower(): value.strip()
                        for line in lines[1:]
                        if ":" in line
                        for key, value in [line.split(":", 1)]
                    }
                except (UnicodeDecodeError, ValueError):
                    await self._async_write_error(writer, 400, "Bad Request")
                    break
                _LOGGER.debug(
                    "H5 HTTP request peer=%s method=%s target=%s range=%s",
                    peer_host,
                    method,
                    target,
                    headers.get("range"),
                )
                if version != "HTTP/1.1":
                    await self._async_write_error(writer, 505, "HTTP Version Not Supported")
                    break

                entry = self._entry_for_request(target, peer_host)
                if entry is None:
                    await self._async_write_error(writer, 404, "Not Found")
                    break
                if tracked != entry.object_id:
                    self._untrack(tracked)
                    tracked = entry.object_id
                    self._track(tracked)
                if method == "HEAD":
                    self._write_headers(
                        writer,
                        "200 OK",
                        [
                            ("Connection", "Keep-Alive"),
                            ("Content-Type", entry.content_type),
                            ("Accept-Ranges", "bytes"),
                            ("Content-Length", str(entry.size)),
                        ],
                    )
                    await writer.drain()
                elif method == "GET":
                    byte_range = self._parse_range(headers.get("range"), entry.size)
                    if byte_range is not None and not self._range_allowed(entry, *byte_range):
                        _LOGGER.debug(
                            "Refusing range %s on synthetic object %s",
                            headers.get("range"),
                            entry.object_id,
                        )
                        byte_range = None
                    if byte_range is None:
                        await self._async_write_range_error(writer, entry.size)
                        break
                    start, end, partial = byte_range
                    _LOGGER.debug(
                        "H5 HTTP response peer=%s status=%s start=%s end=%s total=%s",
                        peer_host,
                        206 if partial else 200,
                        start,
                        end,
                        entry.size,
                    )
                    await self._async_send_file(writer, entry, start, end, partial)
                else:
                    await self._async_write_error(writer, 405, "Method Not Allowed")
                    break

                if headers.get("connection", "").lower() == "close":
                    break
        except (
            aiohttp.ClientError,
            TimeoutError,
            LGMusicFlowStreamError,
            BrokenPipeError,
            ConnectionResetError,
            OSError,
        ) as err:
            _LOGGER.debug("LG Music Flow stream connection ended: %s", err)
        except asyncio.CancelledError:
            _LOGGER.debug("LG Music Flow stream connection ended by a release")
            raise
        finally:
            self._untrack(tracked)
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()

    @staticmethod
    def _parse_range(header: str | None, size: int) -> tuple[int, int, bool] | None:
        """Parse one HTTP byte range."""
        if header is None:
            return 0, size - 1, False
        if not header.startswith("bytes=") or "," in header:
            return None
        left, separator, right = header[6:].partition("-")
        if not separator:
            return None
        try:
            if left:
                start = int(left)
                end = int(right) if right else size - 1
            elif right:
                suffix_length = int(right)
                if suffix_length <= 0:
                    return None
                start = max(0, size - suffix_length)
                end = size - 1
            else:
                return None
        except ValueError:
            return None
        if start < 0 or start >= size or end < start:
            return None
        return start, min(end, size - 1), True

    @staticmethod
    def _range_allowed(entry: PreparedStream, start: int, end: int, partial: bool) -> bool:
        """
        Return whether a parsed range can be served without skipping live audio.

        Finite objects accept every valid range. On a synthetic object only the startup
        and playback requests (starting near the beginning) and the exact empty ID3v1
        tail probe are served.
        """
        if not entry.synthetic or not partial:
            return True
        length = end - start + 1
        if start == entry.size - ID3V1_TAG_BYTES and length == ID3V1_TAG_BYTES:
            return True
        return start <= SYNTHETIC_MAX_START

    async def _async_send_file(
        self,
        writer: asyncio.StreamWriter,
        entry: PreparedStream,
        start: int,
        end: int,
        partial: bool,
    ) -> None:
        """Send one full or partial file response."""
        length = end - start + 1
        headers = [
            ("Connection", "Keep-Alive"),
            ("Content-Type", entry.content_type),
        ]
        if partial:
            headers.append(("Content-Range", f"bytes {start}-{end}/{entry.size}"))
        headers.extend(
            [
                ("Content-Length", str(length)),
                ("Accept-Ranges", "bytes"),
            ]
        )
        self._write_headers(writer, "206 Partial Content" if partial else "200 OK", headers)
        await writer.drain()

        if entry.path is not None:
            await self._async_send_local_range(writer, entry.path, start, length)
        elif entry.upstream_url is not None:
            if start == entry.size - ID3V1_TAG_BYTES and length == ID3V1_TAG_BYTES:
                # The speaker checks for an ID3v1 tag before playback. Music Assistant's
                # live stream has no seekable tail, so report that no tag is present.
                writer.write(bytes(ID3V1_TAG_BYTES))
                await writer.drain()
                return
            if entry.live is not None:
                await entry.live.send_range(writer, start, length)
                return
            # Legacy LG players issue several short range probes before the
            # long playback request. Serve probes from MA's finite /single/
            # endpoint, but preserve /flow/ for the long-lived queue stream.
            upstream_url = entry.upstream_url
            if entry.is_flow and entry.probe_url is not None and length <= PROBE_MAX_BYTES:
                upstream_url = entry.probe_url
            await self._async_send_upstream_range(
                writer,
                upstream_url,
                start,
                length,
                warn_if_short=not entry.is_flow,
            )
        else:
            raise LGMusicFlowStreamError("Prepared stream has no media source")

    @staticmethod
    async def _async_send_local_range(
        writer: asyncio.StreamWriter,
        path: Path,
        start: int,
        length: int,
    ) -> None:
        """Send a byte range from a cached local file."""
        file_handle = await asyncio.to_thread(path.open, "rb")
        try:
            await asyncio.to_thread(file_handle.seek, start)
            remaining = length
            while remaining:
                chunk = await asyncio.to_thread(file_handle.read, min(CHUNK_BYTES, remaining))
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
                remaining -= len(chunk)
        finally:
            await asyncio.to_thread(file_handle.close)

    async def _async_send_upstream_range(
        self,
        writer: asyncio.StreamWriter,
        upstream_url: str,
        start: int,
        length: int,
        *,
        warn_if_short: bool = True,
    ) -> None:
        """Render one range from a Music Assistant stream."""
        session = await self._async_get_session()
        response = await session.get(
            upstream_url,
            allow_redirects=True,
            timeout=aiohttp.ClientTimeout(total=None, connect=10, sock_read=UPSTREAM_READ_TIMEOUT),
        )
        try:
            if response.status >= 400:
                raise LGMusicFlowStreamError(f"Upstream media returned HTTP {response.status}")
            remaining = await _copy_response(response, writer, skip=start, length=length)
            if remaining and warn_if_short:
                _LOGGER.warning(
                    "Music Assistant stream ended %s bytes before its estimated length",
                    remaining,
                )
        finally:
            response.close()

    @staticmethod
    def _write_headers(
        writer: asyncio.StreamWriter,
        status: str,
        headers: list[tuple[str, str]],
    ) -> None:
        """Write an exact HTTP/1.1 status line and ordered headers."""
        lines = [
            f"HTTP/1.1 {status}",
            *(f"{key}: {value}" for key, value in headers),
            "",
            "",
        ]
        writer.write("\r\n".join(lines).encode("latin-1"))

    async def _async_write_error(
        self,
        writer: asyncio.StreamWriter,
        status_code: int,
        reason: str,
    ) -> None:
        """Write a bodyless error and close the connection."""
        self._write_headers(
            writer,
            f"{status_code} {reason}",
            [("Connection", "close"), ("Content-Length", "0")],
        )
        await writer.drain()

    async def _async_write_range_error(
        self,
        writer: asyncio.StreamWriter,
        size: int,
    ) -> None:
        """Write a 416 response for an invalid range."""
        self._write_headers(
            writer,
            "416 Range Not Satisfiable",
            [
                ("Connection", "close"),
                ("Content-Range", f"bytes */{size}"),
                ("Content-Length", "0"),
            ],
        )
        await writer.drain()
