"""Builds the watcher + store + app and runs it with uvicorn.

Kept separate from api.py so `create_app()` stays easy to unit test without
pulling in argument parsing, interface auto-detection, or uvicorn itself.
"""
from __future__ import annotations

import ipaddress
import sys

from .api import create_app
from .arpsweep import conf, local_network
from .store import DeviceStore
from .watcher import ArpWatcher


def build_watcher(
    target: str | None = None,
    iface: str | None = None,
    interval: float = 20.0,
    timeout: float = 2.0,
    retries: int = 2,
    db_path: str = "netviz.db",
) -> ArpWatcher:
    iface = iface or conf.iface
    if target:
        network = ipaddress.ip_network(target, strict=False)
    else:
        iface, network = local_network(iface)

    store = DeviceStore(db_path)
    return ArpWatcher(
        network=network,
        iface=iface,
        interval=interval,
        timeout=timeout,
        retries=retries,
        store=store,
    )


def run_server(
    target: str | None = None,
    iface: str | None = None,
    interval: float = 20.0,
    timeout: float = 2.0,
    retries: int = 2,
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str = "netviz.db",
) -> None:
    import uvicorn

    watcher = build_watcher(target, iface, interval, timeout, retries, db_path)
    app = create_app(watcher)

    print(f"Watching {watcher.network} on {watcher.iface}, every {interval:.0f}s", file=sys.stderr)
    print(f"Device history: {db_path}", file=sys.stderr)
    print(f"API: http://{host}:{port}/api/devices  ws://{host}:{port}/ws", file=sys.stderr)

    uvicorn.run(app, host=host, port=port, log_level="info")
