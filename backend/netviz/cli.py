"""The `netviz` command: sweep once, or serve the live watcher + API."""
from __future__ import annotations

import argparse
import ipaddress
import json
import sys

from .arpsweep import OUI_CACHE, arp_sweep, conf, local_network, print_table, update_oui
from .server import run_server


def _add_target_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-t", "--target", help="CIDR to scan (default: your subnet)")
    parser.add_argument("-i", "--iface", help="network interface (default: Scapy's default)")
    parser.add_argument("--timeout", type=float, default=2.0, help="seconds to wait per round")
    parser.add_argument("--retries", type=int, default=2, help="extra rounds for unanswered hosts")


def cmd_sweep(args: argparse.Namespace) -> int:
    """One-shot ARP sweep: the original `arpsweep.py` behavior."""
    iface = args.iface or conf.iface
    if args.target:
        network = ipaddress.ip_network(args.target, strict=False)
    else:
        iface, network = local_network(iface)

    if network.num_addresses > 65536 and not args.force:
        print(f"Refusing to sweep {network} ({network.num_addresses} addresses); use --force.", file=sys.stderr)
        return 2

    if not OUI_CACHE.exists():
        print("Tip: run 'netviz update-oui' for a complete vendor database.", file=sys.stderr)
    print(f"Sweeping {network} on {iface} ...", file=sys.stderr)

    try:
        devices = arp_sweep(network, iface=iface, timeout=args.timeout, retries=args.retries)
    except PermissionError:
        print("Raw sockets need elevated privileges: run with sudo (or as Administrator).", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps([d.to_dict() for d in devices], indent=2))
    else:
        print_table(devices)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    """Live watcher + FastAPI backend, all in one process."""
    try:
        run_server(
            target=args.target,
            iface=args.iface,
            interval=args.interval,
            timeout=args.timeout,
            retries=args.retries,
            host=args.host,
            port=args.port,
            db_path=args.db,
        )
    except PermissionError:
        print("Raw sockets need elevated privileges: run with sudo (or as Administrator).", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


def cmd_update_oui(args: argparse.Namespace) -> int:
    update_oui()
    print(f"OUI list saved to {OUI_CACHE}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="netviz", description="Realtime Network Visualizer")
    sub = parser.add_subparsers(dest="command", required=True)

    sweep = sub.add_parser("sweep", help="one-shot ARP sweep (table or JSON, then exit)")
    _add_target_args(sweep)
    sweep.add_argument("--json", action="store_true", help="print JSON instead of a table")
    sweep.add_argument("--force", action="store_true", help="allow scanning larger than a /16")
    sweep.set_defaults(func=cmd_sweep)

    serve = sub.add_parser("serve", help="run the live watcher and API")
    _add_target_args(serve)
    serve.add_argument("--interval", type=float, default=20.0, help="seconds between sweeps (default: 20; 15-30 is plenty for a LAN)")
    serve.add_argument("--host", default="127.0.0.1", help="bind address (default: 127.0.0.1)")
    serve.add_argument("--port", type=int, default=8000, help="bind port (default: 8000)")
    serve.add_argument("--db", default="netviz.db", help="SQLite file for device history (default: netviz.db)")
    serve.set_defaults(func=cmd_serve)

    oui = sub.add_parser("update-oui", help="download the IEEE OUI vendor list and exit")
    oui.set_defaults(func=cmd_update_oui)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
