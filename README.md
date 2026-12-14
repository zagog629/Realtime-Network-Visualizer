# Realtime Network Visualizer

Discovers the devices on your local network and streams changes live. A background watcher re-runs an ARP sweep every few seconds with [Scapy](https://scapy.net/), diffs each result against the last one by MAC address, and pushes `joined`, `left`, and `updated` events to clients over a WebSocket. Device history is kept in SQLite, so it survives a restart.

**Status:** the discovery layer, live watcher, SQLite store, and FastAPI backend are working. The web UI is in progress and not part of the repo yet.

## Layout

```
cli.py                  run everything from here
backend/
  netviz/
    arpsweep.py         Device, OUI lookup, arp_sweep() (the discovery layer)
    events.py           DeviceEvent + diff_snapshots() (pure, no I/O)
    store.py            SQLite: current devices + append-only event log
    watcher.py          ArpWatcher: the scan loop, runs sweeps via run_in_executor
    api.py              FastAPI app: /api/devices, /api/events, /ws
    server.py           wires watcher + store + app together and runs uvicorn
    cli.py              argparse commands behind the root cli.py
  tests/
```

## Setup

Requires Python 3.10+ and, on Windows, [Npcap](https://npcap.com/).

```bash
git clone https://github.com/zagog629/Realtime-Network-Visualizer.git
cd Realtime-Network-Visualizer

python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt

python3 cli.py update-oui   # one-time: download the IEEE vendor list
```

## Usage

Everything runs through `cli.py` in the repo root.

```bash
sudo .venv/bin/python cli.py serve                    # live watcher + API
sudo .venv/bin/python cli.py serve --interval 15      # sweep every 15s (default 20)
sudo .venv/bin/python cli.py serve -t 192.168.1.0/24  # a specific range
sudo .venv/bin/python cli.py serve --leave-after 2    # report "left" after 2 missed sweeps (default 3)
sudo .venv/bin/python cli.py sweep                    # one-shot scan, prints a table
sudo .venv/bin/python cli.py sweep --json             # ...or JSON
python3 cli.py update-oui                             # refresh the vendor list
```

`serve` prints the API and WebSocket addresses (default <http://127.0.0.1:8000/api/devices> and `ws://127.0.0.1:8000/ws`). Device history goes in `netviz.db` in the directory you run from; change it with `--db`. `python arpsweep.py` from earlier versions is now `python cli.py sweep`.

Both `sweep` and `serve` refuse a network bigger than a /16 (65,536 addresses) unless you pass `--force`; this applies to an auto-detected subnet too. The vendor list is read once when the process starts, so restart `serve` after running `update-oui`.

### Why `sudo`?

Sending ARP requests means crafting raw Ethernet frames, which needs elevated privileges (root on Linux/macOS, an Administrator terminal on Windows). Plain `sudo python3` uses the system Python and won't see the packages in your virtual environment, so point `sudo` at the venv's interpreter as shown above. `update-oui` doesn't need `sudo`.

Only scan networks you own or have permission to test.

## How the watcher works

- `arp_sweep()` blocks (Scapy's `srp()`), so each sweep runs in a worker thread via `loop.run_in_executor` and the event loop stays free to serve requests.
- After each sweep, the new `{mac: Device}` snapshot is compared to the previous one: a new MAC is `joined`, and a MAC whose IP, hostname, or vendor changed is `updated` (for example after a DHCP lease change).
- A MAC is only `left` once it has missed 3 sweeps in a row (`--leave-after`). ARP replies get dropped, especially by sleeping phones, so a single missed reply no longer produces a `left` followed by a `joined`. Until then the device stays online, and when it is marked offline its `last_seen` is the last sweep it actually answered. The trade-off is that departures are reported a couple of intervals late.
- Events are written to SQLite and sent to every connected WebSocket client.
- On startup the watcher loads the devices last known to be online from the database as its baseline, so a restart doesn't announce every device as newly joined.
- If a reverse-DNS lookup comes back empty on one sweep, the previously known hostname is kept rather than blanked.
- If a sweep raises, the error is recorded (visible as `last_error`) and the loop keeps going.

## API

| Endpoint | Description |
| --- | --- |
| `GET /api/devices` | Full snapshot: `devices`, `network`, `interval`, `last_scan_at`, `last_error`. Includes devices that have left (their `last_seen` shows when). |
| `GET /api/events?limit=100` | Recent event history, newest first. |
| `WS /ws` | On connect, one `snapshot` message (same fields as `/api/devices`), then one message per event. |

WebSocket event message:

```json
{
  "type": "updated",
  "timestamp": 1790540000.5,
  "device": {"ip": "192.168.1.77", "mac": "aa:bb:cc:00:00:10", "hostname": "", "vendor": "", "last_seen": 1790540000.5},
  "changes": {"ip": {"old": "192.168.1.10", "new": "192.168.1.77"}}
}
```

`type` is `joined`, `left`, or `updated`. `changes` is only populated for `updated`. For `left`, `device` is the last known record.

### Cross-origin access

The API is meant to be used from the same address it's served on, so it sends no CORS headers: a page on another website can't read `/api/*` responses in the browser. Browsers don't apply that rule to WebSockets, so `/ws` checks the handshake's `Origin` header itself and refuses (HTTP 403) any origin that isn't the server's own host. Connections with no `Origin` header (scripts, command-line tools) are allowed, since browsers always send one.

This only limits what *websites* can do in your browser. The server binds to `127.0.0.1` by default and there is no authentication, so if you pass `--host 0.0.0.0` anyone who can reach the port can still read your device list with `curl` or any other client.

## Tests

The tests mock the network layer (a fake sweep function stands in for `srp()`), so they need neither root nor a network.

```bash
pip install -r backend/requirements-dev.txt
cd backend && pytest
```

## Known limitations

- **Vendor coverage:** the downloaded IEEE `oui.csv` only covers 24-bit (MA-L) assignments. Some vendors hold 28- or 36-bit blocks that live in separate IEEE registries, so a few devices will show no vendor.
- **Randomized MACs:** phones and modern operating systems often use private, locally administered MAC addresses. No vendor can be derived from these, so they're labeled `(randomized MAC)`. A device that rotates its MAC will show up as a different device.
- **Hostnames:** reverse DNS is used, and many home routers don't publish names for their clients, so the hostname column is often empty.
- **WSL2:** with the default NAT networking, a sweep only sees WSL's virtual subnet. Use [mirrored networking](https://learn.microsoft.com/windows/wsl/networking) or run natively on Windows to scan your real LAN.
- **IPv4 only:** ARP is IPv4-specific; IPv6 devices are found through Neighbor Discovery, which isn't implemented.

## License

See [LICENSE](LICENSE).
