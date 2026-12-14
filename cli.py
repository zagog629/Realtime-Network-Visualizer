#!/usr/bin/env python3
"""Root entry point for the Realtime Network Visualizer.

Run this instead of reaching into backend/ directly:

    python3 cli.py sweep                    # one-shot scan, prints a table
    sudo .venv/bin/python cli.py serve       # live watcher + API
    python3 cli.py update-oui                # refresh the vendor database

`serve` needs the same raw-socket privileges as `sweep` always has, so run
it with sudo (pointed at your venv's interpreter, same as before).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from netviz.cli import main  # noqa: E402  (path must be set up first)

if __name__ == "__main__":
    sys.exit(main())
