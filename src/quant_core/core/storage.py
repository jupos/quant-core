"""Minimal DuckDB store with Windows-safe atomic JSON snapshot writer."""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from quant_core.core.models import Bar, Fill, Quote

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS bars (
    symbol VARCHAR NOT NULL,
    ts_utc TIMESTAMPTZ NOT NULL,
    trade_date DATE NOT NULL,
    open DOUBLE NOT NULL,
    high DOUBLE NOT NULL,
    low DOUBLE NOT NULL,
    close DOUBLE NOT NULL,
    volume DOUBLE NOT NULL,
    adj_close DOUBLE,
    split_factor DOUBLE DEFAULT 1.0,
    div_cash DOUBLE DEFAULT 0.0,
    source VARCHAR NOT NULL,
    PRIMARY KEY (symbol, ts_utc, source)
);
CREATE TABLE IF NOT EXISTS quotes (
    symbol VARCHAR NOT NULL,
    ts_utc TIMESTAMPTZ NOT NULL,
    bid_price DOUBLE NOT NULL,
    ask_price DOUBLE NOT NULL,
    bid_size DOUBLE DEFAULT 0.0,
    ask_size DOUBLE DEFAULT 0.0,
    source VARCHAR NOT NULL,
    PRIMARY KEY (symbol, ts_utc, source)
);
CREATE TABLE IF NOT EXISTS fills (
    order_id VARCHAR PRIMARY KEY,
    ts_utc TIMESTAMPTZ NOT NULL,
    symbol VARCHAR NOT NULL,
    side VARCHAR NOT NULL,
    qty DOUBLE NOT NULL,
    fill_price DOUBLE,
    status VARCHAR NOT NULL,
    strategy_name VARCHAR NOT NULL,
    reason VARCHAR,
    spread_bps DOUBLE DEFAULT 0.0
);
CREATE TABLE IF NOT EXISTS positions (
    symbol VARCHAR PRIMARY KEY,
    qty DOUBLE NOT NULL,
    avg_entry_price DOUBLE NOT NULL,
    realized_pnl DOUBLE NOT NULL,
    updated_utc TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS equity_curve (
    ts_utc TIMESTAMPTZ PRIMARY KEY,
    cash DOUBLE NOT NULL,
    market_value DOUBLE NOT NULL,
    equity DOUBLE NOT NULL
);
"""


def atomic_write_json(path: Path, payload: dict[str, Any], retries: int = 12) -> Path:
    """Windows-safe atomic write retrying transient WinError 5 / file-reader locks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    last_exc: Exception | None = None
    try:
        for attempt in range(retries):
            try:
                tmp.replace(path)
                return path
            except (PermissionError, OSError) as exc:
                last_exc = exc
                if attempt < retries - 1:
                    time.sleep(min(0.5, 0.05 * (attempt + 1)))
                    continue
        assert last_exc is not None
        raise last_exc
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


class BaseStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(str(db_path))
        self.conn.execute(SCHEMA_SQL)

    def __enter__(self) -> BaseStore:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def close(self) -> None:
        self.conn.close()

    def upsert_bars(self, bars: list[Bar]) -> int:
        if not bars:
            return 0
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO bars
            (symbol, ts_utc, trade_date, open, high, low, close, volume, adj_close, split_factor, div_cash, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    b.symbol, b.ts_utc, b.trade_date, b.open, b.high, b.low,
                    b.close, b.volume, b.adj_close, b.split_factor, b.div_cash, b.source,
                )
                for b in bars
            ],
        )
        return len(bars)

    def upsert_quotes(self, quotes: list[Quote]) -> int:
        if not quotes:
            return 0
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO quotes
            (symbol, ts_utc, bid_price, ask_price, bid_size, ask_size, source)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (q.symbol, q.ts_utc, q.bid_price, q.ask_price, q.bid_size, q.ask_size, q.source)
                for q in quotes
            ],
        )
        return len(quotes)

    def record_fill(self, fill: Fill) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO fills
            (order_id, ts_utc, symbol, side, qty, fill_price, status, strategy_name, reason, spread_bps)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                fill.order_id, fill.ts_utc, fill.symbol, fill.side, fill.qty,
                fill.fill_price, fill.status, fill.strategy_name, fill.reason, fill.spread_bps,
            ],
        )

    def upsert_position(
        self, symbol: str, qty: float, avg_entry_price: float, realized_pnl: float, ts_utc: datetime
    ) -> None:
        if abs(qty) < 1e-6:
            self.conn.execute("DELETE FROM positions WHERE symbol = ?", [symbol])
            return
        self.conn.execute(
            """
            INSERT OR REPLACE INTO positions (symbol, qty, avg_entry_price, realized_pnl, updated_utc)
            VALUES (?, ?, ?, ?, ?)
            """,
            [symbol, qty, avg_entry_price, realized_pnl, ts_utc],
        )

    def get_positions(self) -> dict[str, dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT symbol, qty, avg_entry_price, realized_pnl, updated_utc FROM positions"
        ).fetchall()
        return {
            r[0]: {
                "symbol": r[0],
                "qty": float(r[1]),
                "avg_entry_price": float(r[2]),
                "realized_pnl": float(r[3]),
                "updated_utc": r[4],
            }
            for r in rows
        }

    def net_filled_cashflow(self) -> float:
        row = self.conn.execute(
            """
            SELECT COALESCE(SUM(
                CASE WHEN side = 'buy' THEN -(qty * fill_price) ELSE (qty * fill_price) END
            ), 0.0)
            FROM fills
            WHERE status = 'filled' AND fill_price IS NOT NULL
            """
        ).fetchone()
        return float(row[0]) if row and row[0] is not None else 0.0

    def record_equity(self, ts_utc: datetime, cash: float, market_value: float, equity: float) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO equity_curve (ts_utc, cash, market_value, equity) VALUES (?, ?, ?, ?)",
            [ts_utc, cash, market_value, equity],
        )

    def write_snapshot(self, snapshot_path: Path, account: dict[str, float]) -> Path:
        fills_rows = self.conn.execute(
            "SELECT order_id, ts_utc, symbol, side, qty, fill_price, status, strategy_name, reason "
            "FROM fills ORDER BY ts_utc DESC LIMIT 50"
        ).fetchall()
        eq_rows = self.conn.execute(
            "SELECT ts_utc, equity FROM equity_curve ORDER BY ts_utc ASC LIMIT 500"
        ).fetchall()
        state = {
            "generated_utc": datetime.now(timezone.utc).isoformat(),
            "account": account,
            "positions": list(self.get_positions().values()),
            "recent_fills": [
                {
                    "order_id": r[0], "ts_utc": r[1], "symbol": r[2], "side": r[3],
                    "qty": r[4], "fill_price": r[5], "status": r[6], "strategy_name": r[7], "reason": r[8],
                }
                for r in fills_rows
            ],
            "equity_curve": [{"ts_utc": r[0], "equity": float(r[1])} for r in eq_rows],
        }
        return atomic_write_json(snapshot_path, state)
