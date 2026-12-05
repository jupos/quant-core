"""Standalone Tiingo EOD client (raw OHLCV + explicit splitFactor, divCash, adjClose & delisted stocks)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

import httpx

from quant_core.core.models import Bar

TIINGO_DAILY_URL = "https://api.tiingo.com/tiingo/daily/{symbol}/prices"


class TiingoEodClient:
    def __init__(self, api_key: str, timeout: float = 15.0) -> None:
        self.api_key = api_key
        self.timeout = timeout

    def fetch_daily_bars(self, symbols: list[str], start: date, end: date) -> list[Bar]:
        if not self.api_key or not symbols:
            return []
        headers = {
            "Authorization": f"Token {self.api_key}",
            "Content-Type": "application/json",
        }
        params = {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "format": "json",
        }
        out: list[Bar] = []
        with httpx.Client(timeout=self.timeout, headers=headers) as client:
            for sym in symbols:
                resp = client.get(TIINGO_DAILY_URL.format(symbol=sym.upper()), params=params)
                if resp.status_code == 404:
                    continue
                resp.raise_for_status()
                out.extend(self.parse_daily_payload(sym, resp.json()))
        return out

    @staticmethod
    def parse_daily_payload(symbol: str, rows: list[dict[str, Any]]) -> list[Bar]:
        bars: list[Bar] = []
        sym_u = symbol.upper()
        for r in rows or []:
            raw_date = str(r.get("date") or "")[:10]
            if len(raw_date) != 10:
                continue
            t_date = date.fromisoformat(raw_date)
            # Anchor EOD bar to 21:00 UTC (16:00 EST) to avoid UTC-midnight trade_date shifts
            ts_utc = datetime(t_date.year, t_date.month, t_date.day, 21, 0, tzinfo=timezone.utc)
            bars.append(
                Bar(
                    symbol=sym_u,
                    ts_utc=ts_utc,
                    trade_date=t_date,
                    open=float(r["open"]),
                    high=float(r["high"]),
                    low=float(r["low"]),
                    close=float(r["close"]),
                    volume=float(r.get("volume") or 0.0),
                    adj_close=float(r["adjClose"]) if r.get("adjClose") is not None else None,
                    split_factor=float(r.get("splitFactor") or 1.0),
                    div_cash=float(r.get("divCash") or 0.0),
                    source="tiingo_eod",
                )
            )
        return bars
