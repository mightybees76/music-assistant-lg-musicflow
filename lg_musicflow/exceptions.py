"""Exceptions raised by the LG Music Flow provider."""

from __future__ import annotations


class LGMusicFlowError(Exception):
    """Base exception for LG Music Flow communication errors."""


class LGMusicFlowProtocolError(LGMusicFlowError, ValueError):
    """Raised when a speaker frame cannot be decoded."""
