"""Minimal CLI entrypoint for quant_core."""

from __future__ import annotations

import argparse
import json

import uvicorn

from quant_core.core.config import BaseConfig
from quant_core.core.storage import BaseStore
from quant_core.dashboard.server import create_app


def main() -> None:
    parser = argparse.ArgumentParser(prog="quant-core", description="Barebones modular quant trading base.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Create isolated data directories and empty DuckDB schema.")
    sub.add_parser("status", help="Print current snapshot summary JSON.")
    ui = sub.add_parser("serve-ui", help="Run the read-only Lightweight Charts dashboard.")
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=8777)

    args = parser.parse_args()
    cfg = BaseConfig()

    if args.cmd == "init":
        cfg.ensure_dirs()
        with BaseStore(cfg.db_path) as store:
            store.write_snapshot(
                cfg.snapshot_path,
                {"cash": cfg.initial_cash, "market_value": 0.0, "equity": cfg.initial_cash, "daily_pnl_pct": 0.0},
            )
        print(f"Initialized isolated quant-core at {cfg.base_data_dir.resolve()}")
    elif args.cmd == "status":
        if cfg.snapshot_path.exists():
            print(cfg.snapshot_path.read_text(encoding="utf-8"))
        else:
            print(json.dumps({"status": "uninitialized", "data_dir": str(cfg.base_data_dir)}))
    elif args.cmd == "serve-ui":
        uvicorn.run(create_app(cfg), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
