import ipaddress

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from netviz.api import create_app
from netviz.arpsweep import Device
from netviz.events import JOINED, DeviceEvent
from netviz.store import DeviceStore
from netviz.watcher import ArpWatcher

NETWORK = ipaddress.ip_network("192.168.1.0/24")


def _dev(ip, mac, hostname="", vendor=""):
    return Device(ip=ip, mac=mac, hostname=hostname, vendor=vendor, last_seen=100.0)


class Sequence:
    """Same fake-sweep helper as test_watcher.py, so /ws tests exercise the
    real ArpWatcher loop without touching scapy or the network."""

    def __init__(self, snapshots):
        self.snapshots = snapshots
        self.calls = 0

    def __call__(self, *args, **kwargs):
        snap = self.snapshots[min(self.calls, len(self.snapshots) - 1)]
        self.calls += 1
        return snap


def make_app(tmp_path, sweep_fn, interval=3600.0):
    # A large default interval means the loop's automatic first sweep is the
    # only one that can fire during a test unless a test overrides it, so
    # tests that only care about stored/pre-seeded state aren't racing a
    # background sweep.
    store = DeviceStore(tmp_path / "netviz.db")
    watcher = ArpWatcher(network=NETWORK, store=store, sweep_fn=sweep_fn, interval=interval)
    return create_app(watcher, store), watcher, store

# --------------------------------------------------------------------------
# GET /api/devices
# --------------------------------------------------------------------------

def test_get_devices_returns_full_snapshot(tmp_path):
    app, _watcher, store = make_app(tmp_path, Sequence([[]]))
    store.upsert_device(_dev("192.168.1.10", "aa:bb:cc:00:00:01", hostname="pi.lan"))

    with TestClient(app) as client:
        resp = client.get("/api/devices")

    assert resp.status_code == 200
    body = resp.json()
    assert body["network"] == "192.168.1.0/24"
    assert body["interval"] == 3600.0
    assert len(body["devices"]) == 1
    assert body["devices"][0]["hostname"] == "pi.lan"


def test_get_devices_includes_devices_found_by_the_startup_sweep(tmp_path):
    devices = [_dev("192.168.1.20", "bb:bb:bb:00:00:02")]
    app, _watcher, store = make_app(tmp_path, Sequence([devices]))

    with TestClient(app) as client:
        _wait_until(lambda: store.all_devices())
        resp = client.get("/api/devices")

    assert [d["ip"] for d in resp.json()["devices"]] == ["192.168.1.20"]

def test_snapshot_flags_which_devices_are_online(tmp_path):
    online_dev = _dev("192.168.1.10", "aa:bb:cc:00:00:01")
    app, watcher, store = make_app(tmp_path, Sequence([[online_dev]]))
    store.upsert_device(online_dev)
    store.upsert_device(_dev("192.168.1.11", "aa:bb:cc:00:00:02"))
    store.mark_offline("aa:bb:cc:00:00:02")  # a device that left earlier

    with TestClient(app) as client:
        _wait_until(lambda: watcher.last_scan_at is not None)
        by_mac = {d["mac"]: d for d in client.get("/api/devices").json()["devices"]}

    assert by_mac["aa:bb:cc:00:00:01"]["online"] is True
    assert by_mac["aa:bb:cc:00:00:02"]["online"] is False


# --------------------------------------------------------------------------
# GET /api/events
# --------------------------------------------------------------------------

def test_get_events_returns_history(tmp_path):
    app, _watcher, store = make_app(tmp_path, Sequence([[]]))
    store.record_event(DeviceEvent(JOINED, _dev("192.168.1.10", "aa:bb:cc:00:00:01")))

    with TestClient(app) as client:
        resp = client.get("/api/events")

    events = resp.json()["events"]
    assert len(events) == 1
    assert events[0]["type"] == JOINED
    assert events[0]["mac"] == "aa:bb:cc:00:00:01"


def test_get_events_respects_limit(tmp_path):
    app, _watcher, store = make_app(tmp_path, Sequence([[]]))
    for i in range(5):
        store.record_event(DeviceEvent(JOINED, _dev(f"192.168.1.{i}", f"aa:00:00:00:00:0{i}")))

    with TestClient(app) as client:
        resp = client.get("/api/events?limit=2")

    assert len(resp.json()["events"]) == 2

# --------------------------------------------------------------------------
# WebSocket /ws
# --------------------------------------------------------------------------

def test_websocket_sends_snapshot_on_connect(tmp_path):
    app, _watcher, store = make_app(tmp_path, Sequence([[]]))
    store.upsert_device(_dev("192.168.1.10", "aa:bb:cc:00:00:01"))

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            first = ws.receive_json()

    assert first["type"] == "snapshot"
    assert [d["ip"] for d in first["devices"]] == ["192.168.1.10"]


def test_websocket_pushes_joined_event_from_a_later_sweep(tmp_path):
    # First sweep (at startup, before we connect) sees nothing; the second
    # sweep, timed to land after the websocket is open, finds a new device.
    new_device = [_dev("192.168.1.30", "cc:cc:cc:00:00:03")]
    sweep_fn = Sequence([[], new_device])
    app, _watcher, _store = make_app(tmp_path, sweep_fn, interval=0.1)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            snapshot = ws.receive_json()
            assert snapshot["type"] == "snapshot"
            assert snapshot["devices"] == []
            assert snapshot["network"] == "192.168.1.0/24"

            event = ws.receive_json()

    assert event["type"] == "joined"
    assert event["device"]["ip"] == "192.168.1.30"
    assert event["device"]["mac"] == "cc:cc:cc:00:00:03"

# --------------------------------------------------------------------------
# Cross-origin access: other websites must not be able to read the device list
# --------------------------------------------------------------------------

def test_rest_api_grants_no_cross_origin_access(tmp_path):
    """No CORS headers means a browser won't let another site read the response."""
    app, _watcher, _store = make_app(tmp_path, Sequence([[]]))

    with TestClient(app) as client:
        for path in ("/api/devices", "/api/events"):
            resp = client.get(path, headers={"Origin": "https://evil.example"})
            assert "access-control-allow-origin" not in resp.headers
        preflight = client.options(
            "/api/devices",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
        )
        assert "access-control-allow-origin" not in preflight.headers


@pytest.mark.parametrize("origin", [
    "https://evil.example",
    "http://testserver.evil.example",  # our host name as a prefix of theirs
    "http://testserver:9999",          # same host, different port
    "ws://testserver",                 # not a page origin
    "null",                            # sandboxed iframe / file:// page
])
def test_websocket_rejects_foreign_origins(tmp_path, origin):
    app, watcher, store = make_app(tmp_path, Sequence([[]]))
    store.upsert_device(_dev("192.168.1.10", "aa:bb:cc:00:00:01"))

    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect("/ws", headers={"Origin": origin}) as ws:
                ws.receive_json()

    assert excinfo.value.code == 1008
    assert len(watcher._subscribers) == 0


@pytest.mark.parametrize("origin", ["http://testserver", "HTTP://TestServer"])
def test_websocket_accepts_its_own_origin(tmp_path, origin):
    # TestClient sends `Host: testserver`, so this is the same-origin case.
    app, _watcher, store = make_app(tmp_path, Sequence([[]]))
    store.upsert_device(_dev("192.168.1.10", "aa:bb:cc:00:00:01"))

    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers={"Origin": origin}) as ws:
            first = ws.receive_json()

    assert first["type"] == "snapshot"
    assert [d["ip"] for d in first["devices"]] == ["192.168.1.10"]


def test_websocket_accepts_clients_without_an_origin(tmp_path):
    # Browsers always send Origin on a WebSocket handshake; scripts and CLI
    # tools usually don't, and they could fake it anyway.
    app, _watcher, _store = make_app(tmp_path, Sequence([[]]))

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "snapshot"


def test_no_frontend_is_served(tmp_path):
    app, _watcher, _store = make_app(tmp_path, Sequence([[]]))

    with TestClient(app) as client:
        assert client.get("/").status_code == 404

# --------------------------------------------------------------------------

def _wait_until(condition, timeout=2.0, interval=0.02):
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return
        time.sleep(interval)
    raise AssertionError("condition was never satisfied")



def test_websocket_disconnect_unsubscribes_even_when_no_events_flow(tmp_path):
    """Regression, run against a *real* uvicorn server + websocket client.

    The handler used to block on the event queue and only noticed a departed
    client when it next tried to send. On a quiet network that is never, so
    dead subscribers piled up and uvicorn's shutdown hung on them. Starlette's
    TestClient can't catch this (it cancels the handler when the `with` block
    exits, which real servers don't), hence the real server here.
    """
    import socket
    import threading

    import uvicorn
    from websockets.sync.client import connect

    app, watcher, _store = make_app(tmp_path, Sequence([[]]))  # never any events

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        _wait_until(lambda: server.started, timeout=5.0)

        with connect(f"ws://127.0.0.1:{port}/ws") as ws:
            assert '"snapshot"' in ws.recv(timeout=5)
            _wait_until(lambda: len(watcher._subscribers) == 1)
        # Client closed cleanly; no events were ever broadcast.
        _wait_until(lambda: len(watcher._subscribers) == 0, timeout=3.0)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    assert not thread.is_alive(), "server failed to shut down"
