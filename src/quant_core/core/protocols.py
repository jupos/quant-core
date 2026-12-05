"""Clean Protocol boundaries so core NEVER depends on concrete external tools."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol

from quant_core.core.models import AlertEvent, Bar, OrderIntent, Quote


class MarketDataSource(Protocol):
    def fetch_daily_bars(self, symbols: list[str], start: date, end: date) -> list[Bar]: ...
    def fetch_historical_quotes(
        self, symbols: list[str], start_utc: datetime, end_utc: datetime
    ) -> list[Quote]: ...


class AlertSink(Protocol):
    def send(self, event: AlertEvent) -> bool: ...


class FilingsSource(Protocol):
    def fetch_pit_events(
        self, symbols: list[str], as_of_date: date, lookback_days: int = 30
    ) -> list[dict[str, Any]]: ...


class SymbologyResolver(Protocol):
    def resolve_tickers(self, tickers: list[str]) -> dict[str, dict[str, Any]]: ...


class Strategy(Protocol):
    name: str

    def generate_intents(
        self,
        bars_by_symbol: dict[str, list[Bar]],
        quotes_by_symbol: dict[str, Quote],
        positions: dict[str, dict[str, Any]],
        equity: float,
    ) -> list[OrderIntent]: ...


class TearsheetExporter(Protocol):
    def generate(
        self,
        returns_by_date: dict[date, float],
        output_html: Path,
        benchmark_by_date: dict[date, float] | None = None,
    ) -> Path: ...
