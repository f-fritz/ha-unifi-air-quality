"""Message framing used between a UP-AirQuality sensor and its console.

Every WebSocket binary message holds a HEAD frame followed by an optional BODY
frame. Each frame is an 8-byte header and a payload:

    [0]    frame_type      1 = head, 2 = body
    [1]    payload_format  1 = JSON
    [2]    deflated        0 = raw, 1 = zlib
    [3]    reserved        0
    [4:8]  length          u32 big-endian, of the payload as sent
    [8:]   payload

Heads look like ``{"timestamp": ms, "id": uuid, "type": "request" | "response"
| "event", "action": ...}``; events carry ``name`` instead of ``action``. The
sensor's ``timestamp`` is in ms since boot on firmware 1.0.12 and since the
epoch on 1.0.19.

The console can send requests too. The sensor answers with the request's
``id``, sometimes without ``action``, and may add ``errorCode`` and ``error``
to the head. On firmware 1.0.19, ``setConfig {"ringLedBrightness": 10}``
changed the brightness but was answered with ``errorCode -61``.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import struct
from typing import Any
import uuid
import zlib

FRAME_HEAD = 1
FRAME_BODY = 2
FORMAT_JSON = 1

MAX_MESSAGE_BYTES = 1 << 20

TIME_SYNC = "timeSync"
READING_EVENT = "readingEvent"
SET_CONFIG = "setConfig"

_HEADER = struct.Struct(">BBBBI")


class ProtocolError(Exception):
    """A message from the sensor could not be decoded."""


@dataclass(frozen=True, slots=True)
class Message:
    """A decoded message."""

    head: dict[str, Any]
    body: Any = None

    @property
    def type(self) -> str | None:
        """Return ``request``, ``response`` or ``event``."""
        return self.head.get("type")

    @property
    def action(self) -> str | None:
        """Return the request/response action or the event name."""
        return self.head.get("action") or self.head.get("name")

    @property
    def id(self) -> str | None:
        """Return the message id, echoed in responses."""
        return self.head.get("id")

    @property
    def error_code(self) -> int | None:
        """Return the ``errorCode`` of a response, if any."""
        code = self.head.get("errorCode")
        return code if isinstance(code, int) and not isinstance(code, bool) else None


def encode_frame(frame_type: int, payload: Any, *, deflate: bool = False) -> bytes:
    """Encode one JSON frame."""
    data = json.dumps(payload, separators=(",", ":")).encode()
    if deflate:
        data = zlib.compress(data)
    return _HEADER.pack(frame_type, FORMAT_JSON, int(deflate), 0, len(data)) + data


def encode_message(head: dict[str, Any], body: Any, *, deflate: bool = False) -> bytes:
    """Encode a HEAD and a BODY frame into one message."""
    return encode_frame(FRAME_HEAD, head, deflate=deflate) + encode_frame(
        FRAME_BODY, body, deflate=deflate
    )


def decode_message(data: bytes) -> Message:
    """Decode a binary WebSocket message."""
    head: dict[str, Any] | None = None
    body: Any = None
    pos = 0
    while pos < len(data):
        if len(data) - pos < _HEADER.size:
            raise ProtocolError(f"Truncated frame header at byte {pos}")
        frame_type, fmt, deflated, _reserved, length = _HEADER.unpack_from(data, pos)
        pos += _HEADER.size
        payload = data[pos : pos + length]
        if len(payload) != length:
            raise ProtocolError(
                f"Truncated payload: expected {length} bytes, got {len(payload)}"
            )
        pos += length

        if deflated:
            payload = _inflate(payload)
        if fmt != FORMAT_JSON:
            raise ProtocolError(f"Unsupported payload format {fmt}")
        try:
            value = json.loads(payload) if payload else None
        except ValueError as err:
            raise ProtocolError(f"Invalid JSON in frame: {err}") from err

        if frame_type == FRAME_HEAD:
            if not isinstance(value, dict):
                raise ProtocolError("Head frame is not a JSON object")
            head = value
        elif frame_type == FRAME_BODY:
            body = value
        # Unknown frame types are skipped.

    if head is None:
        raise ProtocolError("No head frame in message")
    return Message(head, body)


def _inflate(payload: bytes) -> bytes:
    decompressor = zlib.decompressobj()
    try:
        data = decompressor.decompress(payload, MAX_MESSAGE_BYTES)
    except zlib.error as err:
        raise ProtocolError(f"Invalid zlib data: {err}") from err
    if decompressor.unconsumed_tail:
        raise ProtocolError("Decompressed frame is too large")
    return data


def build_response(request: Message, body: Any, now_ms: int) -> bytes:
    """Encode the response to a request from the sensor."""
    head = {
        "timestamp": now_ms,
        "id": request.id,
        "type": "response",
        "action": request.action,
    }
    return encode_message(head, body)


def build_request(action: str, body: Any, now_ms: int) -> tuple[str, bytes]:
    """Encode a request to the sensor; return its id and the message."""
    request_id = str(uuid.uuid4())
    head = {
        "timestamp": now_ms,
        "id": request_id,
        "type": "request",
        "action": action,
    }
    return request_id, encode_message(head, body)


def respond_to_request(request: Message, now_ms: int) -> bytes:
    """Answer a request: ``timeSync`` gets the console time, others ``{}``."""
    if request.action == TIME_SYNC:
        t0 = request.body.get("t0") if isinstance(request.body, dict) else None
        return build_response(request, {"t0": t0, "t1": now_ms, "t2": now_ms}, now_ms)
    return build_response(request, {}, now_ms)


def parse_reading(body: Any) -> dict[str, float]:
    """Return the numeric values of a ``readingEvent`` body."""
    if not isinstance(body, dict):
        return {}
    return {
        key: value
        for key, value in body.items()
        if isinstance(value, int | float) and not isinstance(value, bool)
    }
