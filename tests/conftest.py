"""Test setup: real Music Assistant when installed, faithful stand-ins otherwise."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
for path in (ROOT, TESTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

HAVE_MUSIC_ASSISTANT = importlib.util.find_spec("music_assistant") is not None

if not HAVE_MUSIC_ASSISTANT:
    import ma_stubs  # noqa: E402

    ma_stubs.install()

if importlib.util.find_spec("aiohttp") is None:
    # aiohttp is always present next to Music Assistant; this only lets the pure logic
    # tests run in a bare interpreter. Network I/O in the tests uses fake sessions.
    import types  # noqa: E402

    aiohttp = types.ModuleType("aiohttp")

    class ClientError(Exception):
        pass

    class ClientTimeout:
        def __init__(self, **kwargs: object) -> None:
            self.__dict__.update(kwargs)

    aiohttp.ClientError = ClientError  # type: ignore[attr-defined]
    aiohttp.ClientTimeout = ClientTimeout  # type: ignore[attr-defined]
    aiohttp.ClientSession = object  # type: ignore[attr-defined]
    aiohttp.ClientResponse = object  # type: ignore[attr-defined]
    sys.modules["aiohttp"] = aiohttp

if HAVE_MUSIC_ASSISTANT and importlib.util.find_spec("zeroconf") is not None:
    # the `mass` fixture: a real Music Assistant server that loads this repository
    pytest_plugins = ["music_assistant.testing"]
