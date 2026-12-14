"""Builds the watcher + store + app and runs it with uvicorn.

Kept separate from api.py so `create_app()` stays easy to unit test without
pulling in argument parsing or uvicorn itself. Working out which network to
watch (and refusing ones that are too big) happens in cli.py, before this.
"""
from __future__ import annotations

import ipaddress
import sys

from .api import create_app
from .store import DeviceStore
from .watcher import ArpWatcher


def build_watcher(
    network: ipaddress.IPv4Network,
    iface: str | None = None,
    interval: float = 20.0,
    timeout: float = 2.0,
    retries: int = 2,
    leave_after: int = 3,
    db_path: str = "netviz.db",
) -> ArpWatcher:
    return ArpWatcher(
        network=network,
        iface=iface,
        interval=interval,
        timeout=timeout,
        retries=retries,
        leave_after=leave_after,
        store=DeviceStore(db_path),
    )


def run_server(
    network: ipaddress.IPv4Network,
    iface: str | None = None,
    interval: float = 20.0,
    timeout: float = 2.0,
    retries: int = 2,
    leave_after: int = 3,
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str = "netviz.db",
) -> None:
    import uvicorn

    watcher = build_watcher(network, iface, interval, timeout, retries, leave_after, db_path)
    app = create_app(watcher)

    print(f"Watching {watcher.network} on {watcher.iface}, every {interval:.0f}s", file=sys.stderr)
    print(f"Device history: {db_path}", file=sys.stderr)
    print(f"API: http://{host}:{port}/api/devices  ws://{host}:{port}/ws", file=sys.stderr)

    uvicorn.run(app, host=host, port=port, log_level="info")
