"""Framework-independent port of the proven HA LG Music Flow stream server."""
from __future__ import annotations
import asyncio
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
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlsplit, urlunsplit
import aiohttp

_LOGGER = logging.getLogger(__name__)
STREAM_PORT = 8192
STREAM_TTL_SECONDS = 15 * 60
FLOW_STREAM_TTL_SECONDS = 24 * 60 * 60
FLOW_STREAM_BYTES = (1 << 31) - 1
MAX_STREAM_BYTES = 256 * 1024 * 1024
DOWNLOAD_TIMEOUT_SECONDS = 180
REQUEST_HEADER_LIMIT = 32 * 1024
MP3_BYTES_PER_SECOND = 320_000 // 8
ID3V1_TAG_BYTES = 128
_MEDIA_PATH = re.compile(r"^/audio-item-([0-9a-f-]{36})-(\d+)$", re.IGNORECASE)

class LGMusicFlowStreamError(RuntimeError):
    """Raised when a stream cannot be prepared or served."""

def finite_stream_url(url: str) -> str:
    parsed = urlsplit(url)
    if "/flow/" not in parsed.path:
        return url
    return urlunsplit(parsed._replace(path=parsed.path.replace("/flow/", "/single/", 1)))

@dataclass(slots=True)
class PreparedStream:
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

class LGMusicFlowStreamManager:
    """Serve the exact HTTP contract used by the working HA integration."""
    def __init__(self, port: int = STREAM_PORT, *, session: aiohttp.ClientSession | None = None, allow_any_client: bool = False) -> None:
        self.port = port
        self.server_uuid = str(uuid.uuid4())
        self._server: asyncio.AbstractServer | None = None
        self._entries: dict[str, PreparedStream] = {}
        self._prepare_lock = asyncio.Lock()
        self._session = session
        self._owns_session = False
        self.allow_any_client = allow_any_client

    async def _async_get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession()
            self._owns_session = True
        return self._session

    async def async_start(self) -> None:
        if self._server is not None:
            return
        try:
            self._server = await asyncio.start_server(self._async_handle_client, host="0.0.0.0", port=self.port)
        except OSError as err:
            raise LGMusicFlowStreamError(f"Could not bind LG Music Flow stream server on port {self.port}: {err}") from err
        _LOGGER.info("LG Music Flow stream server listening on port %s", self.port)

    async def async_stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
            await server.wait_closed()
        entries = list(self._entries.values())
        self._entries.clear()
        await asyncio.gather(*(asyncio.to_thread(self._unlink, e.path) for e in entries if e.path is not None))
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None
            self._owns_session = False

    async def async_prepare(self, upstream_url: str, *, allowed_host: str, content_type_hint: str | None = None, duration: int = 0) -> PreparedStream:
        original_url = upstream_url
        original_parsed = urlsplit(original_url)
        if original_parsed.scheme not in {"http", "https"} or not original_parsed.netloc:
            raise LGMusicFlowStreamError("Media URL must be HTTP or HTTPS")
        is_ma_flow = duration > 0 and "/flow/" in original_parsed.path and original_parsed.path.casefold().endswith(".mp3")
        upstream_url = finite_stream_url(upstream_url)
        parsed = urlsplit(upstream_url)
        async with self._prepare_lock:
            await self._async_cleanup_expired()
            await self._async_release_for_host(allowed_host)
            if is_ma_flow:
                return await self._async_register_stream(allowed_host=allowed_host, content_type="audio/mpeg", size=FLOW_STREAM_BYTES, upstream_url=original_url, probe_url=upstream_url, is_flow=True, ttl=FLOW_STREAM_TTL_SECONDS)
            is_ma_mp3 = duration > 0 and "/single/" in parsed.path and parsed.path.casefold().endswith(".mp3")
            if is_ma_mp3:
                return await self._async_register_stream(allowed_host=allowed_host, content_type="audio/mpeg", size=duration * MP3_BYTES_PER_SECOND, upstream_url=upstream_url)
            path: Path | None = None
            response: aiohttp.ClientResponse | None = None
            file_handle = None
            try:
                session = await self._async_get_session()
                response = await session.get(upstream_url, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=DOWNLOAD_TIMEOUT_SECONDS, connect=10))
                if response.status >= 400:
                    raise LGMusicFlowStreamError(f"Upstream media returned HTTP {response.status}")
                if response.content_length is not None and response.content_length > MAX_STREAM_BYTES:
                    raise LGMusicFlowStreamError("Media exceeds the 256 MiB limit")
                path, file_handle = await asyncio.to_thread(self._create_temp_file, Path(parsed.path).suffix or ".bin")
                size = 0
                async for chunk in response.content.iter_chunked(128 * 1024):
                    size += len(chunk)
                    if size > MAX_STREAM_BYTES:
                        raise LGMusicFlowStreamError("Media exceeds the 256 MiB limit")
                    await asyncio.to_thread(file_handle.write, chunk)
                await asyncio.to_thread(file_handle.flush)
                await asyncio.to_thread(file_handle.close)
                file_handle = None
                if size == 0:
                    raise LGMusicFlowStreamError("Upstream media returned an empty body")
                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip() or content_type_hint or mimetypes.guess_type(parsed.path)[0] or "application/octet-stream"
                prepared = await self._async_register_stream(allowed_host=allowed_host, content_type=content_type, size=size, path=path)
                return prepared
            except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                raise LGMusicFlowStreamError(f"Could not download media: {err}") from err
            finally:
                if response is not None:
                    response.release()
                if file_handle is not None:
                    await asyncio.to_thread(file_handle.close)
                if path is not None and not any(e.path == path for e in self._entries.values()):
                    await asyncio.to_thread(self._unlink, path)

    async def _async_register_stream(self, *, allowed_host: str, content_type: str, size: int, path: Path | None = None, upstream_url: str | None = None, probe_url: str | None = None, is_flow: bool = False, ttl: int = STREAM_TTL_SECONDS) -> PreparedStream:
        object_id = self._new_object_id()
        local_address = await asyncio.to_thread(self._source_address_for, allowed_host)
        media_path = f"/audio-item-{self.server_uuid}-{object_id}"
        prepared = PreparedStream(object_id, f"http://{local_address}:{self.port}{media_path}", path, upstream_url, probe_url, is_flow, content_type, size, allowed_host, time.monotonic() + ttl)
        self._entries[object_id] = prepared
        return prepared

    async def async_release(self, object_id: str | None) -> None:
        if object_id is None:
            return
        entry = self._entries.pop(object_id, None)
        if entry is not None and entry.path is not None:
            await asyncio.to_thread(self._unlink, entry.path)

    async def _async_release_for_host(self, host: str) -> None:
        for object_id in [oid for oid, entry in self._entries.items() if entry.allowed_host == host]:
            await self.async_release(object_id)

    async def _async_cleanup_expired(self) -> None:
        now = time.monotonic()
        for object_id in [oid for oid, entry in self._entries.items() if entry.expires_at <= now]:
            await self.async_release(object_id)

    def _new_object_id(self) -> str:
        while True:
            object_id = str(secrets.randbits(63))
            if object_id not in self._entries:
                return object_id

    @staticmethod
    def _source_address_for(host: str) -> str:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((host, 9))
            return str(probe.getsockname()[0])

    @staticmethod
    def _create_temp_file(suffix: str) -> tuple[Path, BinaryIO]:
        descriptor, raw_path = tempfile.mkstemp(prefix="lg-musicflow-", suffix=suffix)
        try:
            return Path(raw_path), os.fdopen(descriptor, "wb")
        except Exception:
            os.close(descriptor)
            raise

    @staticmethod
    def _unlink(path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass

    def _entry_for_request(self, target: str, peer_host: str) -> PreparedStream | None:
        match = _MEDIA_PATH.fullmatch(urlsplit(target).path)
        if match is None or match.group(1).lower() != self.server_uuid.lower():
            return None
        entry = self._entries.get(match.group(2))
        if entry is None or entry.expires_at <= time.monotonic():
            return None
        if not self.allow_any_client and ipaddress.ip_address(peer_host) != ipaddress.ip_address(entry.allowed_host):
            return None
        return entry

    async def _async_handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        peer_host = str(peer[0]) if peer else ""
        try:
            while True:
                try:
                    raw_headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
                except (asyncio.IncompleteReadError, asyncio.TimeoutError):
                    break
                if len(raw_headers) > REQUEST_HEADER_LIMIT:
                    await self._async_write_error(writer, 431, "Request Header Fields Too Large")
                    break
                try:
                    lines = raw_headers.decode("latin-1").split("\r\n")
                    method, target, version = lines[0].split(" ", 2)
                    headers = {key.strip().lower(): value.strip() for line in lines[1:] if ":" in line for key, value in [line.split(":", 1)]}
                except (UnicodeDecodeError, ValueError):
                    await self._async_write_error(writer, 400, "Bad Request")
                    break
                _LOGGER.info("H5 HTTP request peer=%s method=%s target=%s range=%s connection=%s", peer_host, method, target, headers.get("range"), headers.get("connection"))
                if version != "HTTP/1.1":
                    await self._async_write_error(writer, 505, "HTTP Version Not Supported")
                    break
                entry = self._entry_for_request(target, peer_host)
                if entry is None:
                    await self._async_write_error(writer, 404, "Not Found")
                    break
                if method == "HEAD":
                    self._write_headers(writer, "200 OK", [("Connection", "Keep-Alive"), ("Content-Type", entry.content_type), ("Accept-Ranges", "bytes"), ("Content-Length", str(entry.size))])
                    await writer.drain()
                    _LOGGER.info("H5 HTTP response peer=%s status=200 HEAD length=%s keep_alive=true", peer_host, entry.size)
                elif method == "GET":
                    byte_range = self._parse_range(headers.get("range"), entry.size)
                    if byte_range is None:
                        await self._async_write_range_error(writer, entry.size)
                        break
                    start, end, partial = byte_range
                    _LOGGER.info("H5 HTTP response peer=%s status=%s start=%s end=%s total=%s", peer_host, 206 if partial else 200, start, end, entry.size)
                    await self._async_send_file(writer, entry, start, end, partial)
                else:
                    await self._async_write_error(writer, 405, "Method Not Allowed")
                    break
                if headers.get("connection", "").lower() == "close":
                    break
        except (aiohttp.ClientError, LGMusicFlowStreamError, BrokenPipeError, ConnectionResetError, OSError) as err:
            _LOGGER.debug("LG Music Flow stream connection ended: %s", err)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    @staticmethod
    def _parse_range(header: str | None, size: int) -> tuple[int, int, bool] | None:
        if header is None:
            return 0, size - 1, False
        if not header.startswith("bytes=") or "," in header:
            return None
        left, separator, right = header[6:].partition("-")
        if not separator:
            return None
        try:
            if left:
                start = int(left); end = int(right) if right else size - 1
            elif right:
                suffix_length = int(right)
                if suffix_length <= 0:
                    return None
                start = max(0, size - suffix_length); end = size - 1
            else:
                return None
        except ValueError:
            return None
        if start < 0 or start >= size or end < start:
            return None
        return start, min(end, size - 1), True

    async def _async_send_file(self, writer: asyncio.StreamWriter, entry: PreparedStream, start: int, end: int, partial: bool) -> None:
        length = end - start + 1
        headers = [("Connection", "Keep-Alive"), ("Content-Type", entry.content_type)]
        if partial:
            headers.append(("Content-Range", f"bytes {start}-{end}/{entry.size}"))
        headers.extend([("Content-Length", str(length)), ("Accept-Ranges", "bytes")])
        self._write_headers(writer, "206 Partial Content" if partial else "200 OK", headers)
        await writer.drain()
        if entry.path is not None:
            await self._async_send_local_range(writer, entry.path, start, length)
        elif entry.upstream_url is not None:
            if start == entry.size - ID3V1_TAG_BYTES and length == ID3V1_TAG_BYTES:
                writer.write(bytes(ID3V1_TAG_BYTES)); await writer.drain(); return
            upstream_url = entry.upstream_url
            if entry.is_flow and entry.probe_url is not None and length <= 256 * 1024:
                upstream_url = entry.probe_url
            await self._async_send_upstream_range(writer, upstream_url, start, length, warn_if_short=not entry.is_flow)
        else:
            raise LGMusicFlowStreamError("Prepared stream has no media source")

    @staticmethod
    async def _async_send_local_range(writer: asyncio.StreamWriter, path: Path, start: int, length: int) -> None:
        file_handle = await asyncio.to_thread(path.open, "rb")
        try:
            await asyncio.to_thread(file_handle.seek, start)
            remaining = length
            while remaining:
                chunk = await asyncio.to_thread(file_handle.read, min(128 * 1024, remaining))
                if not chunk:
                    break
                writer.write(chunk); await writer.drain(); remaining -= len(chunk)
        finally:
            await asyncio.to_thread(file_handle.close)

    async def _async_send_upstream_range(self, writer: asyncio.StreamWriter, upstream_url: str, start: int, length: int, *, warn_if_short: bool = True) -> None:
        session = await self._async_get_session()
        response = await session.get(upstream_url, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=None, connect=10))
        try:
            if response.status >= 400:
                raise LGMusicFlowStreamError(f"Upstream media returned HTTP {response.status}")
            skip, remaining = start, length
            async for chunk in response.content.iter_chunked(128 * 1024):
                if skip:
                    skipped = min(skip, len(chunk)); chunk = chunk[skipped:]; skip -= skipped
                    if not chunk:
                        continue
                if len(chunk) > remaining:
                    chunk = chunk[:remaining]
                writer.write(chunk); await writer.drain(); remaining -= len(chunk)
                if remaining == 0:
                    break
            if remaining and warn_if_short:
                _LOGGER.warning("Music Assistant stream ended %s bytes before its estimated length", remaining)
        finally:
            response.close()

    @staticmethod
    def _write_headers(writer: asyncio.StreamWriter, status: str, headers: list[tuple[str, str]]) -> None:
        writer.write("\r\n".join([f"HTTP/1.1 {status}", *(f"{k}: {v}" for k, v in headers), "", ""]).encode("latin-1"))

    async def _async_write_error(self, writer: asyncio.StreamWriter, status_code: int, reason: str) -> None:
        self._write_headers(writer, f"{status_code} {reason}", [("Connection", "close"), ("Content-Length", "0")])
        await writer.drain()

    async def _async_write_range_error(self, writer: asyncio.StreamWriter, size: int) -> None:
        self._write_headers(writer, "416 Range Not Satisfiable", [("Connection", "close"), ("Content-Range", f"bytes */{size}"), ("Content-Length", "0")])
        await writer.drain()

# Backward-compatible test/API alias from the earlier extracted adapter.
LGMusicFlowStreamManager._range = staticmethod(LGMusicFlowStreamManager._parse_range)
LGMusicFlowStreamAdapter = LGMusicFlowStreamManager
