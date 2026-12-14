"""FastAPI layer: a snapshot endpoint, an event-history endpoint, and the
WebSocket that pushes device events in real time instead of on refresh.

`create_app()` takes an already-built ArpWatcher + DeviceStore so tests can
inject a fake watcher (no scapy, no thread pool, no real network) the same
way the existing pytest suite mocks `srp`.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from .store import DeviceStore
from .watcher import ArpWatcher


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

    # Left permissive so a frontend on another host can call this API
    # during development.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET"],
        allow_headers=["*"],
    )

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
