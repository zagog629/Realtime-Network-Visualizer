import sqlite3

import pytest

from netviz.arpsweep import Device
from netviz.events import JOINED, LEFT, DeviceEvent
from netviz.store import DeviceStore


def _dev(ip, mac, hostname="", vendor="", last_seen=100.0):
    return Device(ip=ip, mac=mac, hostname=hostname, vendor=vendor, last_seen=last_seen)


def test_upsert_then_all_devices(tmp_path):
    store = DeviceStore(tmp_path / "netviz.db")
    store.upsert_device(_dev("192.168.1.10", "aa:bb:cc:00:00:01", hostname="pi.lan"))

    devices = store.all_devices()

    assert len(devices) == 1
    assert devices[0].ip == "192.168.1.10"
    assert devices[0].hostname == "pi.lan"


def test_upsert_is_an_update_on_conflict(tmp_path):
    store = DeviceStore(tmp_path / "netviz.db")
    mac = "aa:bb:cc:00:00:01"
    store.upsert_device(_dev("192.168.1.10", mac, last_seen=100.0))
    store.upsert_device(_dev("192.168.1.11", mac, last_seen=200.0))  # DHCP moved it

    devices = store.all_devices()

    assert len(devices) == 1
    assert devices[0].ip == "192.168.1.11"
    assert devices[0].last_seen == 200.0


def test_mark_offline_excludes_from_online_devices(tmp_path):
    store = DeviceStore(tmp_path / "netviz.db")
    mac = "aa:bb:cc:00:00:01"
    store.upsert_device(_dev("192.168.1.10", mac))

    store.mark_offline(mac, when=150.0)

    assert store.online_devices() == {}
    all_devices = store.all_devices()
    assert len(all_devices) == 1  # still in history, just not online


def test_online_devices_keyed_by_mac(tmp_path):
    store = DeviceStore(tmp_path / "netviz.db")
    store.upsert_device(_dev("192.168.1.10", "aa:bb:cc:00:00:01"))
    store.upsert_device(_dev("192.168.1.11", "aa:bb:cc:00:00:02"))

    online = store.online_devices()

    assert set(online) == {"aa:bb:cc:00:00:01", "aa:bb:cc:00:00:02"}


def test_record_event_and_recent_events(tmp_path):
    store = DeviceStore(tmp_path / "netviz.db")
    dev = _dev("192.168.1.10", "aa:bb:cc:00:00:01")
    store.record_event(DeviceEvent(JOINED, dev, timestamp=1.0))
    store.record_event(DeviceEvent(LEFT, dev, timestamp=2.0))

    events = store.recent_events(limit=10)

    assert len(events) == 2
    assert events[0]["type"] == LEFT  # newest first
    assert events[1]["type"] == JOINED


@pytest.fixture
def opened(monkeypatch):
    """Every sqlite3 connection opened during the test, in order."""
    conns = []
    real_connect = sqlite3.connect

    def tracking_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        conns.append(conn)
        return conn

    monkeypatch.setattr(sqlite3, "connect", tracking_connect)
    return conns


def test_every_connection_is_closed(tmp_path, opened):
    store = DeviceStore(tmp_path / "netviz.db")
    dev = _dev("192.168.1.10", "aa:bb:cc:00:00:01")
    store.upsert_device(dev)
    store.touch_last_seen(dev.mac, 200.0)
    store.record_event(DeviceEvent(JOINED, dev))
    store.mark_offline(dev.mac, 300.0)
    store.all_devices()
    store.online_devices()
    store.recent_events()

    assert len(opened) == 8
    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")


def test_failed_write_is_rolled_back_and_closed(tmp_path, opened):
    store = DeviceStore(tmp_path / "netviz.db")

    with pytest.raises(sqlite3.IntegrityError):
        with store._connect() as conn:
            conn.execute("INSERT INTO events (ts, type, mac, ip) VALUES (1, 'joined', 'm', '1.2.3.4')")
            conn.execute("INSERT INTO devices (mac, ip, first_seen, last_seen) VALUES ('m', NULL, 1, 1)")

    assert store.recent_events() == []  # first insert rolled back with the second
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[1].execute("SELECT 1")  # [0] was DeviceStore.__init__


def test_history_survives_reopening_the_same_file(tmp_path):
    """Simulates a restart: a fresh DeviceStore instance on the same path
    should see everything the previous instance wrote."""
    db_path = tmp_path / "netviz.db"

    first = DeviceStore(db_path)
    first.upsert_device(_dev("192.168.1.10", "aa:bb:cc:00:00:01", hostname="pi.lan"))
    first.record_event(DeviceEvent(JOINED, _dev("192.168.1.10", "aa:bb:cc:00:00:01")))

    second = DeviceStore(db_path)  # fresh instance, same file

    assert len(second.all_devices()) == 1
    assert second.all_devices()[0].hostname == "pi.lan"
    assert len(second.recent_events()) == 1
