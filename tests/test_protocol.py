"""Wire framing: encrypted round trip and malformed frames."""

from __future__ import annotations

import struct

import pytest

from lg_musicflow.exceptions import LGMusicFlowError, LGMusicFlowProtocolError
from lg_musicflow.protocol import (
    HEADER_ENCRYPTED,
    HEADER_PLAINTEXT,
    HEADER_SIZE,
    decode_payload,
    encode_frame,
)

PAYLOAD = {"msg": "VOLUME_SETTING", "data": {"vol": 53, "fadetime": 0, "name": "Küche"}}


def test_encrypted_round_trip() -> None:
    frame = encode_frame(PAYLOAD)
    frame_type, size = struct.unpack(">BI", frame[:HEADER_SIZE])
    assert frame_type == HEADER_ENCRYPTED
    assert size == len(frame) - HEADER_SIZE
    assert size % 16 == 0
    assert decode_payload(frame_type, frame[HEADER_SIZE:]) == PAYLOAD


def test_plaintext_round_trip() -> None:
    frame = encode_frame(PAYLOAD, encrypted=False)
    assert frame[0] == HEADER_PLAINTEXT
    assert frame[HEADER_SIZE:].endswith(b"\n")
    assert decode_payload(frame[0], frame[HEADER_SIZE:]) == PAYLOAD


def test_encrypted_body_is_not_plaintext() -> None:
    assert b"VOLUME_SETTING" not in encode_frame(PAYLOAD)


def test_not_block_aligned() -> None:
    with pytest.raises(LGMusicFlowProtocolError):
        decode_payload(HEADER_ENCRYPTED, b"x" * 15)


def test_invalid_padding() -> None:
    body = encode_frame(PAYLOAD)[HEADER_SIZE:]
    corrupted = body[:-1] + bytes([body[-1] ^ 0xFF])
    with pytest.raises(LGMusicFlowProtocolError):
        decode_payload(HEADER_ENCRYPTED, corrupted)


def test_invalid_json() -> None:
    with pytest.raises(LGMusicFlowProtocolError):
        decode_payload(HEADER_PLAINTEXT, b"{not json")


def test_json_must_be_object() -> None:
    with pytest.raises(LGMusicFlowProtocolError):
        decode_payload(HEADER_PLAINTEXT, b"[1, 2]")


def test_protocol_error_is_a_communication_error() -> None:
    assert issubclass(LGMusicFlowProtocolError, LGMusicFlowError)
    assert issubclass(LGMusicFlowProtocolError, ValueError)
