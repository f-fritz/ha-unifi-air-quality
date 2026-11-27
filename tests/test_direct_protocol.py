"""Tests for the direct-mode message framing."""

from __future__ import annotations

import json
from pathlib import Path
import struct
import zlib

import pytest

from custom_components.unifi_air_quality.direct.protocol import (
    FRAME_BODY,
    FRAME_HEAD,
    MAX_MESSAGE_BYTES,
    ProtocolError,
    decode_message,
    encode_frame,
    encode_message,
    parse_reading,
    respond_to_request,
)

SESSION = json.loads(
    (Path(__file__).parent / "fixtures" / "direct_session.json").read_text()
)
TIME_SYNC, READING, _ = ((m["head"], m["body"]) for m in SESSION["messages"])


def test_frame_layout() -> None:
    """A frame is an 8-byte header followed by the JSON payload."""
    frame = encode_frame(FRAME_BODY, {"t0": 1})
    assert frame[:4] == bytes([FRAME_BODY, 1, 0, 0])
    assert struct.unpack(">I", frame[4:8])[0] == len(frame) - 8
    assert json.loads(frame[8:]) == {"t0": 1}


@pytest.mark.parametrize("deflate", [False, True])
def test_round_trip(deflate: bool) -> None:
    """Captured messages survive encoding, with and without zlib."""
    head, body = READING
    message = decode_message(encode_message(head, body, deflate=deflate))
    assert message.head == head
    assert message.body == body
    assert message.type == "event"
    assert message.action == "readingEvent"


def test_head_without_body() -> None:
    """The body frame is optional."""
    message = decode_message(encode_frame(FRAME_HEAD, {"type": "event"}))
    assert message.body is None


def test_unknown_frame_type_is_skipped() -> None:
    """Frames other than head and body are ignored."""
    data = encode_frame(FRAME_HEAD, {"id": "x"}) + encode_frame(9, [1, 2])
    assert decode_message(data).head == {"id": "x"}


@pytest.mark.parametrize(
    ("data", "error"),
    [
        (b"\x01\x01\x00", "Truncated frame header"),
        (encode_frame(FRAME_HEAD, {"a": 1})[:-1], "Truncated payload"),
        (encode_frame(FRAME_BODY, {}), "No head frame"),
        (encode_frame(FRAME_HEAD, [1]), "not a JSON object"),
        (struct.pack(">BBBBI", 1, 2, 0, 0, 2) + b"{}", "Unsupported payload format"),
        (struct.pack(">BBBBI", 1, 1, 0, 0, 3) + b"{x}", "Invalid JSON"),
        (struct.pack(">BBBBI", 1, 1, 1, 0, 3) + b"abc", "Invalid zlib"),
    ],
)
def test_invalid_messages(data: bytes, error: str) -> None:
    """Malformed input raises ProtocolError."""
    with pytest.raises(ProtocolError, match=error):
        decode_message(data)


def test_decompression_is_capped() -> None:
    """A frame that inflates past the limit is rejected."""
    bomb = zlib.compress(b" " * (MAX_MESSAGE_BYTES + 1))
    data = struct.pack(">BBBBI", 1, 1, 1, 0, len(bomb)) + bomb
    with pytest.raises(ProtocolError, match="too large"):
        decode_message(data)


def test_time_sync_response() -> None:
    """timeSync is answered with the request id, t0 and the console time."""
    head, body = TIME_SYNC
    request = decode_message(encode_message(head, body))
    reply = decode_message(respond_to_request(request, 1_795_764_409_363))
    assert reply.head == {
        "timestamp": 1_795_764_409_363,
        "id": head["id"],
        "type": "response",
        "action": "timeSync",
    }
    assert reply.body == {
        "t0": body["t0"],
        "t1": 1_795_764_409_363,
        "t2": 1_795_764_409_363,
    }


def test_other_requests_get_empty_response() -> None:
    """Unknown requests are acknowledged with an empty body."""
    request = decode_message(
        encode_message({"id": "r1", "type": "request", "action": "getConfig"}, None)
    )
    reply = decode_message(respond_to_request(request, 5))
    assert reply.head["action"] == "getConfig"
    assert reply.head["id"] == "r1"
    assert reply.body == {}


def test_parse_reading() -> None:
    """Numeric values are kept; anything else is dropped."""
    _, body = READING
    assert parse_reading(body) == body
    assert parse_reading({"co2": 600, "flag": True, "note": "x", "n": None}) == {
        "co2": 600
    }
    assert parse_reading(None) == {}
