"""Console listener that adopted UP-AirQuality sensors connect to.

After ``/api/adopt`` the sensor opens ``wss://<console>:7442/`` with the
``ucp4`` subprotocol and identifies itself in ``x-*`` headers. It asks for a
``timeSync`` first and then sends a ``readingEvent`` every 15 seconds.

Things seen on real hardware (firmware 1.0.12 and 1.0.19) that this handles:

* After a power cycle the sensor reconnects without its ``x-token``, so
  connections are matched on ``x-ident`` (the MAC), not on the token.
* A sensor that loses power leaves a half-open connection. Connections that
  are silent for ``idle_timeout`` are closed, and a new connection from the
  same MAC replaces the old one.

``send_request`` sends a request to a connected sensor, such as ``setConfig``,
and waits for the response with the same id.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
import ssl
import time
from typing import Any, Protocol

from aiohttp import WSCloseCode, WSMsgType, web

from .client import CONSOLE_PORT, normalize_mac
from .protocol import (
    MAX_MESSAGE_BYTES,
    READING_EVENT,
    Message,
    ProtocolError,
    build_request,
    decode_message,
    parse_reading,
    respond_to_request,
)

_LOGGER = logging.getLogger(__name__)

SUBPROTOCOL = "ucp4"
DEFAULT_IDLE_TIMEOUT = 60.0
DEFAULT_REQUEST_TIMEOUT = 10.0


class SensorNotConnected(Exception):
    """The sensor has no open connection."""


@dataclass(frozen=True, slots=True)
class SensorConnection:
    """What a sensor reports about itself when it connects."""

    mac: str
    ip: str | None
    model: str | None
    sysid: str | None
    guid: str | None
    adopted: bool
    token: str | None

    @classmethod
    def from_request(cls, request: web.BaseRequest) -> SensorConnection:
        """Build from the WebSocket upgrade request."""
        headers = request.headers
        return cls(
            mac=normalize_mac(headers.get("x-ident", "")),
            ip=headers.get("x-ip") or request.remote,
            model=headers.get("x-type"),
            sysid=headers.get("x-sysid"),
            guid=headers.get("x-guid"),
            adopted=headers.get("x-adopted") == "true",
            token=headers.get("x-token"),
        )


class SensorListener(Protocol):
    """Receives one sensor's events. Called from the event loop."""

    def on_connected(self, connection: SensorConnection) -> None:
        """Handle the sensor connecting."""

    def on_reading(self, values: dict[str, float], timestamp: int | None) -> None:
        """Handle a reading.

        ``timestamp`` is the sensor's clock in ms: since boot on firmware
        1.0.12, since the epoch on 1.0.19. Use the time of receipt instead.
        """

    def on_disconnected(self) -> None:
        """Handle the sensor's connection closing."""


class ConsoleServer:
    """Accept connections from registered sensors and dispatch their readings."""

    def __init__(
        self,
        ssl_context: ssl.SSLContext,
        *,
        host: str | None = None,
        port: int = CONSOLE_PORT,
        idle_timeout: float = DEFAULT_IDLE_TIMEOUT,
    ) -> None:
        """Initialize the server; ``host=None`` listens on all interfaces."""
        self._ssl_context = ssl_context
        self._host = host
        self._port = port
        self._idle_timeout = idle_timeout
        self._listeners: dict[str, SensorListener] = {}
        self._sockets: dict[str, web.WebSocketResponse] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        # Requests awaiting a response, per sensor MAC and request id.
        self._pending: dict[str, dict[str, asyncio.Future[Message]]] = {}
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

    @property
    def port(self) -> int:
        """Return the bound port (useful when started with port 0)."""
        if self._runner is not None and self._runner.addresses:
            return int(self._runner.addresses[0][1])
        return self._port

    async def start(self) -> None:
        """Start listening."""
        app = web.Application()
        app.router.add_get("/{tail:.*}", self._handle)
        self._runner = web.AppRunner(app, handle_signals=False, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(
            self._runner, self._host, self._port, ssl_context=self._ssl_context
        )
        await self._site.start()

    async def stop(self) -> None:
        """Close every connection and stop listening."""
        for ws in list(self._sockets.values()):
            await ws.close(code=WSCloseCode.GOING_AWAY, message=b"shutdown")
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._runner is not None:
            await self._runner.cleanup()
        self._runner = self._site = None

    def register(self, mac: str, listener: SensorListener) -> Callable[[], None]:
        """Accept connections from ``mac``; return a function that undoes it."""
        mac = normalize_mac(mac)
        self._listeners[mac] = listener

        def unregister() -> None:
            if self._listeners.get(mac) is listener:
                del self._listeners[mac]
                if (ws := self._sockets.get(mac)) is not None:
                    self._close_later(ws, b"unregistered")

        return unregister

    def is_connected(self, mac: str) -> bool:
        """Return whether ``mac`` has an open connection."""
        return normalize_mac(mac) in self._sockets

    async def send_request(
        self,
        mac: str,
        action: str,
        body: Any,
        *,
        timeout: float = DEFAULT_REQUEST_TIMEOUT,
    ) -> Message:
        """Send a request to a connected sensor and return its response.

        Raise ``SensorNotConnected`` if the sensor is not connected or the
        connection closes before the response, ``TimeoutError`` if no
        response arrives within ``timeout``.
        """
        mac = normalize_mac(mac)
        if (ws := self._sockets.get(mac)) is None or ws.closed:
            raise SensorNotConnected(mac)
        request_id, data = build_request(action, body, int(time.time() * 1000))
        future: asyncio.Future[Message] = asyncio.get_running_loop().create_future()
        pending = self._pending.setdefault(mac, {})
        pending[request_id] = future
        try:
            try:
                await ws.send_bytes(data)
            except (ConnectionError, RuntimeError) as err:
                raise SensorNotConnected(mac) from err
            async with asyncio.timeout(timeout):
                return await future
        finally:
            pending.pop(request_id, None)

    def _close_later(self, ws: web.WebSocketResponse, reason: bytes) -> None:
        task = asyncio.get_running_loop().create_task(
            ws.close(code=WSCloseCode.GOING_AWAY, message=reason)  # type: ignore[arg-type]
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        connection = SensorConnection.from_request(request)
        mac = connection.mac
        if not mac or mac not in self._listeners:
            _LOGGER.debug(
                "Rejected connection from %s (unknown sensor %r)",
                request.remote,
                mac or None,
            )
            return web.Response(status=403)

        ws = web.WebSocketResponse(
            protocols=(SUBPROTOCOL,),
            autoping=True,
            heartbeat=None,
            compress=False,
            max_msg_size=MAX_MESSAGE_BYTES,
        )
        await ws.prepare(request)

        if (previous := self._sockets.get(mac)) is not None:
            _LOGGER.debug("Sensor %s reconnected, closing its old connection", mac)
            self._close_later(previous, b"replaced")
        self._sockets[mac] = ws
        _LOGGER.debug("Sensor %s connected from %s", mac, connection.ip)
        self._notify(mac, "on_connected", connection)

        try:
            await self._receive_loop(mac, ws)
        finally:
            if self._sockets.get(mac) is ws:
                del self._sockets[mac]
                self._fail_pending(mac)
                self._notify(mac, "on_disconnected")
            if not ws.closed:
                await ws.close()
            _LOGGER.debug("Sensor %s disconnected (code %s)", mac, ws.close_code)
        return ws

    async def _receive_loop(self, mac: str, ws: web.WebSocketResponse) -> None:
        while True:
            try:
                msg = await ws.receive(timeout=self._idle_timeout)
            except TimeoutError:
                _LOGGER.debug("Sensor %s silent for %ss", mac, self._idle_timeout)
                return
            if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED):
                return
            if msg.type is WSMsgType.ERROR:
                _LOGGER.debug("Sensor %s connection error: %s", mac, ws.exception())
                return
            if msg.type is not WSMsgType.BINARY:
                _LOGGER.debug("Sensor %s sent unexpected %s message", mac, msg.type)
                continue
            try:
                message = decode_message(msg.data)
            except ProtocolError as err:
                _LOGGER.debug("Sensor %s sent an undecodable message: %s", mac, err)
                continue
            await self._dispatch(mac, ws, message)

    async def _dispatch(
        self, mac: str, ws: web.WebSocketResponse, message: Message
    ) -> None:
        if message.type == "request":
            await ws.send_bytes(respond_to_request(message, int(time.time() * 1000)))
        elif message.type == "response":
            future = self._pending.get(mac, {}).get(message.id or "")
            if future is not None and not future.done():
                future.set_result(message)
            else:
                _LOGGER.debug("Sensor %s sent an unexpected response %s", mac, message)
        elif message.action == READING_EVENT:
            timestamp = message.head.get("timestamp")
            self._notify(
                mac,
                "on_reading",
                parse_reading(message.body),
                timestamp if isinstance(timestamp, int) else None,
            )
        else:
            _LOGGER.debug(
                "Sensor %s sent unhandled %s %r", mac, message.type, message.action
            )

    def _fail_pending(self, mac: str) -> None:
        # Requests went out on the connection that just closed: no response.
        for future in self._pending.pop(mac, {}).values():
            if not future.done():
                future.set_exception(SensorNotConnected(mac))

    def _notify(self, mac: str, method: str, *args: object) -> None:
        if (listener := self._listeners.get(mac)) is None:
            return
        try:
            getattr(listener, method)(*args)
        except Exception:
            _LOGGER.exception("Error in %s for sensor %s", method, mac)
