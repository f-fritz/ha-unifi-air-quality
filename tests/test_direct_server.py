"""Tests for the direct-mode console listener, over a real TLS socket."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
import json
from pathlib import Path
import ssl

import aiohttp
import pytest

from custom_components.unifi_air_quality.direct.protocol import (
    decode_message,
    encode_message,
)
from custom_components.unifi_air_quality.direct.server import (
    ConsoleServer,
    SensorConnection,
    SensorNotConnected,
)
from custom_components.unifi_air_quality.direct.tls import (
    create_server_ssl_context,
    ensure_certificate,
)

# The listener needs real sockets, which the HA test plugin blocks by default.
pytestmark = pytest.mark.usefixtures("socket_enabled")

SESSION = json.loads(
    (Path(__file__).parent / "fixtures" / "direct_session.json").read_text()
)
FIRST_HEADERS: dict[str, str] = SESSION["headers_first_adoption"]
REBOOT_HEADERS: dict[str, str] = SESSION["headers_after_reboot"]
MAC = FIRST_HEADERS["x-ident"]
TIME_SYNC, READING_1, READING_2 = ((m["head"], m["body"]) for m in SESSION["messages"])


def _sensor_headers(headers: dict[str, str]) -> dict[str, str]:
    # aiohttp sets the subprotocol header itself from ``protocols``.
    return {
        k: v
        for k, v in headers.items()
        if k.lower() not in ("sec-websocket-protocol", "user-agent")
    }


class Recorder:
    """A SensorListener that records calls."""

    def __init__(self) -> None:
        """Initialize."""
        self.events: list[tuple] = []
        self.changed = asyncio.Event()

    def on_connected(self, connection: SensorConnection) -> None:
        """Record a connection."""
        self._add(("connected", connection))

    def on_reading(self, values: dict[str, float], timestamp: int | None) -> None:
        """Record a reading."""
        self._add(("reading", values, timestamp))

    def on_disconnected(self) -> None:
        """Record a disconnect."""
        self._add(("disconnected",))

    def _add(self, event: tuple) -> None:
        self.events.append(event)
        self.changed.set()

    async def wait_for(self, count: int) -> None:
        """Wait until ``count`` events were recorded."""
        async with asyncio.timeout(5):
            while len(self.events) < count:
                self.changed.clear()
                await self.changed.wait()

    def kinds(self) -> list[str]:
        """Return the event names."""
        return [event[0] for event in self.events]


@pytest.fixture(scope="module")
def ssl_context(tmp_path_factory: pytest.TempPathFactory) -> ssl.SSLContext:
    """Return a server context with a throwaway certificate."""
    return create_server_ssl_context(*ensure_certificate(tmp_path_factory.mktemp("c")))


@pytest.fixture
async def server(ssl_context: ssl.SSLContext) -> AsyncGenerator[ConsoleServer]:
    """Run a listener on a free localhost port."""
    srv = ConsoleServer(ssl_context, host="127.0.0.1", port=0, idle_timeout=5)
    await srv.start()
    yield srv
    await srv.stop()


@pytest.fixture
async def http() -> AsyncGenerator[aiohttp.ClientSession]:
    """Return a client session playing the sensor."""
    async with aiohttp.ClientSession() as session:
        yield session


async def _connect(
    http: aiohttp.ClientSession,
    server: ConsoleServer,
    headers: dict[str, str] = FIRST_HEADERS,
) -> aiohttp.ClientWebSocketResponse:
    return await http.ws_connect(
        f"wss://127.0.0.1:{server.port}/",
        protocols=("ucp4",),
        headers=_sensor_headers(headers),
        ssl=False,
    )


async def test_unknown_sensor_is_rejected(
    server: ConsoleServer, http: aiohttp.ClientSession
) -> None:
    """Only registered MACs may connect."""
    with pytest.raises(aiohttp.WSServerHandshakeError) as err:
        await _connect(http, server)
    assert err.value.status == 403


async def test_session(server: ConsoleServer, http: aiohttp.ClientSession) -> None:
    """Replay the captured session: connect, timeSync, readings, close."""
    listener = Recorder()
    server.register(MAC, listener)
    ws = await _connect(http, server)
    assert ws.protocol == "ucp4"

    await listener.wait_for(1)
    connection = listener.events[0][1]
    assert connection == SensorConnection(
        mac=MAC,
        ip="192.168.1.50",
        model="UP-AirQuality",
        sysid="aea6",
        guid="00000000-0000-0000-0000-000000000001",
        adopted=False,
        token="11111111-2222-3333-4444-555555555555",
    )
    assert server.is_connected(MAC)

    await ws.send_bytes(encode_message(*TIME_SYNC))
    reply = decode_message(await ws.receive_bytes(timeout=5))
    assert reply.head["id"] == TIME_SYNC[0]["id"]
    assert reply.head["type"] == "response"
    assert reply.body["t0"] == TIME_SYNC[1]["t0"]

    await ws.send_bytes(encode_message(*READING_1))
    await ws.send_bytes(encode_message(*READING_2, deflate=True))
    await listener.wait_for(3)
    assert listener.events[1] == ("reading", READING_1[1], 111364)
    assert listener.events[2] == ("reading", READING_2[1], 126364)

    await ws.close()
    await listener.wait_for(4)
    assert listener.kinds() == ["connected", "reading", "reading", "disconnected"]
    assert not server.is_connected(MAC)


async def test_reconnect_after_reboot_has_no_token(
    server: ConsoleServer, http: aiohttp.ClientSession
) -> None:
    """After a power cycle the sensor connects without x-token."""
    listener = Recorder()
    server.register(MAC, listener)
    ws = await _connect(http, server, REBOOT_HEADERS)
    await listener.wait_for(1)
    connection = listener.events[0][1]
    assert connection.token is None
    assert connection.adopted is True
    await ws.close()


async def test_new_connection_replaces_old(
    server: ConsoleServer, http: aiohttp.ClientSession
) -> None:
    """A half-open old connection is closed without reporting a disconnect."""
    listener = Recorder()
    server.register(MAC, listener)
    old = await _connect(http, server)
    await listener.wait_for(1)
    new = await _connect(http, server, REBOOT_HEADERS)
    await listener.wait_for(2)

    msg = await old.receive(timeout=5)
    assert msg.type is aiohttp.WSMsgType.CLOSE
    await asyncio.sleep(0.05)
    assert listener.kinds() == ["connected", "connected"]
    assert server.is_connected(MAC)

    await new.send_bytes(encode_message(*READING_1))
    await listener.wait_for(3)
    await new.close()
    await listener.wait_for(4)
    assert listener.kinds() == ["connected", "connected", "reading", "disconnected"]


async def test_idle_connection_is_closed(
    ssl_context: ssl.SSLContext, http: aiohttp.ClientSession
) -> None:
    """A connection that goes silent is dropped."""
    server = ConsoleServer(ssl_context, host="127.0.0.1", port=0, idle_timeout=0.2)
    await server.start()
    try:
        listener = Recorder()
        server.register(MAC, listener)
        ws = await _connect(http, server)
        await listener.wait_for(2)
        assert listener.kinds() == ["connected", "disconnected"]
        assert (await ws.receive(timeout=5)).type is aiohttp.WSMsgType.CLOSE
    finally:
        await server.stop()


async def test_unregister_closes_connection(
    server: ConsoleServer, http: aiohttp.ClientSession
) -> None:
    """Unregistering a sensor drops its connection and stops callbacks."""
    listener = Recorder()
    unregister = server.register(MAC, listener)
    ws = await _connect(http, server)
    await listener.wait_for(1)
    unregister()
    assert (await ws.receive(timeout=5)).type is aiohttp.WSMsgType.CLOSE
    await asyncio.sleep(0.05)
    assert listener.kinds() == ["connected"]
    assert not server.is_connected(MAC)


async def test_bad_messages_keep_connection(
    server: ConsoleServer, http: aiohttp.ClientSession
) -> None:
    """Undecodable, text and unhandled messages are ignored."""
    listener = Recorder()
    server.register(MAC, listener)
    ws = await _connect(http, server)
    await listener.wait_for(1)
    await ws.send_bytes(b"\x01\x01")
    await ws.send_str("hello")
    await ws.send_bytes(encode_message({"type": "event", "name": "alertEvent"}, {}))
    await ws.send_bytes(encode_message(*READING_1))
    await listener.wait_for(2)
    assert listener.kinds() == ["connected", "reading"]
    await ws.close()


async def test_listener_errors_are_contained(
    server: ConsoleServer, http: aiohttp.ClientSession
) -> None:
    """An exception in a listener does not drop the connection."""

    class Broken(Recorder):
        def on_reading(self, values: dict[str, float], timestamp: int | None) -> None:
            self._add(("reading",))
            raise RuntimeError("boom")

    listener = Broken()
    server.register(MAC, listener)
    ws = await _connect(http, server)
    await ws.send_bytes(encode_message(*READING_1))
    await ws.send_bytes(encode_message(*READING_2))
    await listener.wait_for(3)
    assert listener.kinds() == ["connected", "reading", "reading"]
    await ws.close()


async def _answer_next_request(
    ws: aiohttp.ClientWebSocketResponse, head_extra: dict | None = None
):
    """Play the sensor: answer the next request, without ``action`` as seen."""
    request = decode_message(await ws.receive_bytes(timeout=5))
    head = {"timestamp": 1, "id": request.id, "type": "response", **(head_extra or {})}
    await ws.send_bytes(encode_message(head, {}))
    return request


async def test_send_request(server: ConsoleServer, http: aiohttp.ClientSession) -> None:
    """A request reaches the sensor and its response is returned by id."""
    listener = Recorder()
    server.register(MAC, listener)
    ws = await _connect(http, server)
    await listener.wait_for(1)

    send = asyncio.create_task(
        server.send_request(MAC, "setConfig", {"ringLedBrightness": 10})
    )
    request = await _answer_next_request(ws, {"errorCode": -61, "error": " [195]"})
    assert request.type == "request"
    assert request.action == "setConfig"
    assert request.body == {"ringLedBrightness": 10}
    response = await send
    assert response.id == request.id
    assert response.error_code == -61

    send = asyncio.create_task(server.send_request(MAC, "setConfig", {}))
    await _answer_next_request(ws)
    assert (await send).error_code is None
    await ws.close()


async def test_send_request_failures(
    server: ConsoleServer, http: aiohttp.ClientSession
) -> None:
    """Not connected, no response, and a connection closing all fail."""
    with pytest.raises(SensorNotConnected):
        await server.send_request(MAC, "setConfig", {})

    listener = Recorder()
    server.register(MAC, listener)
    ws = await _connect(http, server)
    await listener.wait_for(1)

    with pytest.raises(TimeoutError):
        await server.send_request(MAC, "setConfig", {}, timeout=0.05)
    await ws.receive_bytes(timeout=5)  # the unanswered request

    send = asyncio.create_task(server.send_request(MAC, "setConfig", {}))
    await ws.receive_bytes(timeout=5)
    await ws.close()
    with pytest.raises(SensorNotConnected):
        await send
