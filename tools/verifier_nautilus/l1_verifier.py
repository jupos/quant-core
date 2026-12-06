"""Standalone NautilusTrader (LGPL-3.0) L1 verification harness scaffold.

Strictly decoupled from `quant_core.core` live execution:
1. Exports normalized `Quote` / `Bar` records to clean Parquet files for `ParquetDataCatalog`.
2. Configures independent L1 fill/slippage/latency verification when `nautilus_trader` extra is installed.
3. Quantifies execution drag between your vectorized backtest and L1 quote-tick replay.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from quant_core.core.models import Quote


@dataclass(frozen=True)
class L1VerificationConfig:
    latency_ms: int = 250
    prob_fill_on_limit: float = 0.75
    prob_slippage: float = 0.50
    random_seed: int = 42
    max_acceptable_drag_bps_yr: float = 50.0


def has_nautilus_trader() -> bool:
    try:
        import nautilus_trader  # noqa: F401
        return True
    except ImportError:
        return False


def _to_utc_ns(ts: datetime) -> int:
    ts_utc = ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)
    return int(ts_utc.timestamp() * 1_000_000_000)


def export_quotes_to_parquet(quotes: list[Quote], output_path: Path) -> Path:
    """Write normalized L1 quotes to Parquet ready for NautilusTrader ParquetDataCatalog ingestion."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "symbol": q.symbol,
            "ts_event_ns": _to_utc_ns(q.ts_utc),
            "bid_price": q.bid_price,
            "ask_price": q.ask_price,
            "bid_size": q.bid_size,
            "ask_size": q.ask_size,
            "spread_bps": q.spread_bps,
            "source": q.source,
        }
        for q in quotes
    ]
    df = pd.DataFrame(rows)
    df.to_parquet(output_path, index=False)
    return output_path


def summarize_execution_drag(
    vectorized_cagr: float,
    l1_cagr: float,
    config: L1VerificationConfig | None = None,
) -> dict[str, Any]:
    cfg = config or L1VerificationConfig()
    drag_bps = round((vectorized_cagr - l1_cagr) * 10_000.0, 2)
    return {
        "vectorized_cagr": vectorized_cagr,
        "l1_cagr": l1_cagr,
        "execution_drag_bps_yr": drag_bps,
        "within_tolerance": abs(drag_bps) <= cfg.max_acceptable_drag_bps_yr,
        "nautilus_installed": has_nautilus_trader(),
    }
