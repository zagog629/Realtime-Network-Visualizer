"""FastAPI layer: a snapshot endpoint, an event-history endpoint, and the
WebSocket that pushes device events in real time instead of on refresh.

`create_app()` takes an already-built ArpWatcher + DeviceStore so tests can
inject a fake watcher (no scapy, no thread pool, no real network) the same
way the existing pytest suite mocks `srp`.

There is deliberately no CORS middleware: clients are meant to be served
from this same address, so browsers' same-origin policy already stops other
sites from reading the REST responses. WebSockets aren't covered by that
policy, so /ws checks the Origin header itself (see `_origin_allowed`).
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, status

from .store import DeviceStore
from .watcher import ArpWatcher


def _origin_allowed(origin: str | None, host: str | None) -> bool:
    """True if a WebSocket handshake's Origin is this server's own host.

    Browsers always send Origin on a WebSocket handshake, so a page on
    another site shows up here with its own origin and is refused. A missing
    Origin means a non-browser client (a script, websocat, ...); those can
    put any Origin they like, so refusing them would add no protection.
    """
    if origin is None:
        return True
    if not host:
        return False
    parts = urlsplit(origin)
    # "null" (sandboxed iframes, file:// pages) has no scheme and is refused.
    return parts.scheme in ("http", "https") and parts.netloc.lower() == host.lower()


async def _wait_for_disconnect(websocket: WebSocket) -> None:
    """Return once the client goes away. Anything it sends is ignored."""
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return


def create_app(watcher: ArpWatcher, store: DeviceStore | None = None) -> FastAPI:
    store = store or watcher.store

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await watcher.start()
        try:
            yield
        finally:
            await watcher.stop()

    app = FastAPI(title="Realtime Network Visualizer", lifespan=lifespan)
    app.state.watcher = watcher
    app.state.store = store

    def _snapshot_payload() -> dict:
        online = set(store.online_devices())
        return {
            "devices": [
                {**d.to_dict(), "online": d.mac in online}
                for d in store.all_devices()
            ],
            "network": str(watcher.network),
            "interval": watcher.interval,
            "last_scan_at": watcher.last_scan_at,
            "last_error": watcher.last_error,
        }

    @app.get("/api/devices")
    def get_devices() -> dict:
        """A full snapshot of every known device, online or not."""
        return _snapshot_payload()

    @app.get("/api/events")
    def get_events(limit: int = 100) -> dict:
        """Recent joined/left/updated history, newest first."""
        return {"events": store.recent_events(limit=limit)}

    @app.websocket("/ws")
    async def ws_devices(websocket: WebSocket) -> None:
        if not _origin_allowed(websocket.headers.get("origin"), websocket.headers.get("host")):
            # Closing before accept() makes the server answer the handshake
            # with HTTP 403, so the page never gets a single message.
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        await websocket.accept()
        queue = watcher.subscribe()
        # Watch the socket for the client leaving *while* we wait for events.
        # Without this the handler only notices a departed client when it next
        # tries to send, which on a quiet network is never: dead subscribers
        # pile up and uvicorn's shutdown hangs waiting on them.
        disconnected = asyncio.create_task(_wait_for_disconnect(websocket))
        getter: asyncio.Task | None = None
        try:
            # A fresh snapshot on connect, so a client has everything it needs
            # before the next scheduled sweep produces its first event -- it
            # doesn't need to call the REST endpoint at all, the socket is a
            # complete data source on its own.
            await websocket.send_json({"type": "snapshot", **_snapshot_payload()})
            while not disconnected.done():
                getter = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait(
                    {getter, disconnected}, return_when=asyncio.FIRST_COMPLETED
                )
                if getter in done:
                    await websocket.send_json(getter.result().to_dict())
        except WebSocketDisconnect:
            pass
        finally:
            for task in (getter, disconnected):
                if task is not None and not task.done():
                    task.cancel()
            watcher.unsubscribe(queue)

    return app
