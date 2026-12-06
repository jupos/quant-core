"""Standalone Alpaca Historical Consolidated SIP (>15 min delayed on Free Basic plan).

Uses official Alpaca Market Data REST API with `feed=sip` and automatically clamps
`end_utc` to at least 16 minutes in the past when `enforce_free_sip_delay=True`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from quant_core.core.models import Bar, Quote
from quant_core.core.sessions import get_session_info

ALPACA_DATA_BASE = "https://data.alpaca.markets/v2/stocks"


class AlpacaHistoricalSipClient:
    def __init__(
        self,
        api_key: str,
        secret_key: str,
        *,
        enforce_free_sip_delay: bool = True,
        timeout: float = 15.0,
    ) -> None:
        self.api_key = api_key
        self.secret_key = secret_key
        self.enforce_free_sip_delay = enforce_free_sip_delay
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {
            "APCA-API-KEY-ID": self.api_key,
            "APCA-API-SECRET-KEY": self.secret_key,
        }

    def clamp_end_utc(self, end_utc: datetime, now_utc: datetime | None = None) -> datetime:
        end_z = end_utc.replace(tzinfo=timezone.utc) if end_utc.tzinfo is None else end_utc.astimezone(timezone.utc)
        if not self.enforce_free_sip_delay:
            return end_z
        ref = now_utc or datetime.now(timezone.utc)
        max_allowed = ref - timedelta(minutes=16)
        return min(end_z, max_allowed)

    def fetch_historical_quotes(
        self,
        symbols: list[str],
        start_utc: datetime,
        end_utc: datetime,
        limit: int = 1000,
        max_pages: int = 20,
    ) -> list[Quote]:
        if not (self.api_key and self.secret_key) or not symbols:
            return []
        safe_end = self.clamp_end_utc(end_utc)
        start_z = start_utc.replace(tzinfo=timezone.utc) if start_utc.tzinfo is None else start_utc.astimezone(timezone.utc)
        if start_z >= safe_end:
            return []

        params = {
            "symbols": ",".join(s.upper() for s in symbols),
            "start": start_z.isoformat().replace("+00:00", "Z"),
            "end": safe_end.isoformat().replace("+00:00", "Z"),
            "feed": "sip",
            "limit": str(limit),
        }
        all_quotes: list[Quote] = []
        page_token: str | None = None
        with httpx.Client(timeout=self.timeout, headers=self._headers()) as client:
            for _ in range(max(1, max_pages)):
                req_params = dict(params)
                if page_token:
                    req_params["page_token"] = page_token
                resp = client.get(f"{ALPACA_DATA_BASE}/quotes", params=req_params)
                resp.raise_for_status()
                payload = resp.json()
                all_quotes.extend(self.parse_quotes_payload(payload))
                page_token = payload.get("next_page_token")
                if not page_token:
                    break
        return all_quotes

    @staticmethod
    def parse_quotes_payload(payload: dict[str, Any]) -> list[Quote]:
        out: list[Quote] = []
        by_sym = payload.get("quotes") or {}
        for sym, rows in by_sym.items():
            for r in rows or []:
                bp = float(r.get("bp") or 0.0)
                ap = float(r.get("ap") or 0.0)
                if bp <= 0 or ap <= 0 or ap < bp:
                    continue
                ts = datetime.fromisoformat(str(r["t"]).replace("Z", "+00:00")).astimezone(timezone.utc)
                out.append(
                    Quote(
                        symbol=sym.upper(),
                        ts_utc=ts,
                        bid_price=bp,
                        ask_price=ap,
                        bid_size=float(r.get("bs") or 0.0),
                        ask_size=float(r.get("as") or 0.0),
                        source="alpaca_sip_hist",
                    )
                )
        return out

    def fetch_bars(
        self,
        symbols: list[str],
        start_utc: datetime,
        end_utc: datetime,
        timeframe: str = "1Min",
        adjustment: str = "split",
        limit: int = 1000,
        max_pages: int = 20,
    ) -> list[Bar]:
        if not (self.api_key and self.secret_key) or not symbols:
            return []
        safe_end = self.clamp_end_utc(end_utc)
        start_z = start_utc.replace(tzinfo=timezone.utc) if start_utc.tzinfo is None else start_utc.astimezone(timezone.utc)
        if start_z >= safe_end:
            return []

        params = {
            "symbols": ",".join(s.upper() for s in symbols),
            "timeframe": timeframe,
            "start": start_z.isoformat().replace("+00:00", "Z"),
            "end": safe_end.isoformat().replace("+00:00", "Z"),
            "feed": "sip",
            "adjustment": adjustment,
            "limit": str(limit),
        }
        all_bars: list[Bar] = []
        page_token: str | None = None
        with httpx.Client(timeout=self.timeout, headers=self._headers()) as client:
            for _ in range(max(1, max_pages)):
                req_params = dict(params)
                if page_token:
                    req_params["page_token"] = page_token
                resp = client.get(f"{ALPACA_DATA_BASE}/bars", params=req_params)
                resp.raise_for_status()
                payload = resp.json()
                all_bars.extend(self.parse_bars_payload(payload, timeframe=timeframe))
                page_token = payload.get("next_page_token")
                if not page_token:
                    break
        return all_bars

    @staticmethod
    def parse_bars_payload(payload: dict[str, Any], timeframe: str = "1Min") -> list[Bar]:
        out: list[Bar] = []
        by_sym = payload.get("bars") or {}
        for sym, rows in by_sym.items():
            for r in rows or []:
                ts = datetime.fromisoformat(str(r["t"]).replace("Z", "+00:00")).astimezone(timezone.utc)
                out.append(
                    Bar(
                        symbol=sym.upper(),
                        ts_utc=ts,
                        trade_date=get_session_info(ts).trade_date,
                        open=float(r["o"]),
                        high=float(r["h"]),
                        low=float(r["l"]),
                        close=float(r["c"]),
                        volume=float(r.get("v") or 0.0),
                        source=f"alpaca_sip_{timeframe}",
                    )
                )
        return out
