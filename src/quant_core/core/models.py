"""Core immutable domain models for quant_core."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal


@dataclass(frozen=True)
class Bar:
    symbol: str
    ts_utc: datetime
    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    source: str
    adj_close: float | None = None
    split_factor: float = 1.0
    div_cash: float = 0.0


@dataclass(frozen=True)
class Quote:
    symbol: str
    ts_utc: datetime
    bid_price: float
    ask_price: float
    bid_size: float = 0.0
    ask_size: float = 0.0
    source: str = "unknown"

    @property
    def mid_price(self) -> float:
        return (self.bid_price + self.ask_price) / 2.0

    @property
    def spread_bps(self) -> float:
        mid = self.mid_price
        if mid <= 0:
            return 0.0
        return ((self.ask_price - self.bid_price) / mid) * 10_000.0


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: Literal["buy", "sell"]
    target_notional: float
    order_type: Literal["market", "limit"]
    quote: Quote
    strategy_name: str
    reason: str = ""
    is_risk_reducing: bool = False


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    reject_reason: str
    approved_qty: float
    enforced_order_type: Literal["market", "limit"]
    limit_price: float | None = None


@dataclass(frozen=True)
class Fill:
    order_id: str
    ts_utc: datetime
    symbol: str
    side: Literal["buy", "sell"]
    qty: float
    fill_price: float | None
    status: Literal["filled", "rejected", "unfilled_limit"]
    strategy_name: str
    reason: str = ""
    spread_bps: float = 0.0


@dataclass(frozen=True)
class AlertEvent:
    title: str
    message: str
    priority: Literal["low", "default", "high", "urgent"] = "default"
    tags: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
