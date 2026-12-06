"""Minimal reference strategy (20/50 SMA trend filter) — replace or extend with your own."""

from __future__ import annotations

from typing import Any

from quant_core.core.models import Bar, OrderIntent, Quote


class SimpleSmaStrategy:
    name = "example_sma_20_50"

    def __init__(self, fast: int = 20, slow: int = 50, target_weight: float = 0.10) -> None:
        self.fast = fast
        self.slow = slow
        self.target_weight = target_weight

    def generate_intents(
        self,
        bars_by_symbol: dict[str, list[Bar]],
        quotes_by_symbol: dict[str, Quote],
        positions: dict[str, dict[str, Any]],
        equity: float,
    ) -> list[OrderIntent]:
        intents: list[OrderIntent] = []
        for sym, bars in bars_by_symbol.items():
            quote = quotes_by_symbol.get(sym)
            if quote is None or len(bars) < self.slow:
                continue
            ordered = sorted(bars, key=lambda b: b.ts_utc)
            closes = [b.adj_close if b.adj_close is not None else b.close for b in ordered]
            sma_fast = sum(closes[-self.fast :]) / self.fast
            sma_slow = sum(closes[-self.slow :]) / self.slow
            pos = positions.get(sym)
            held_qty = float(pos["qty"]) if pos else 0.0

            if sma_fast > sma_slow and held_qty <= 0.0:
                intents.append(
                    OrderIntent(
                        symbol=sym,
                        side="buy",
                        target_notional=equity * self.target_weight,
                        order_type="limit",
                        quote=quote,
                        strategy_name=self.name,
                        reason=f"sma{self.fast}>{self.slow}",
                    )
                )
            elif sma_fast < sma_slow and held_qty > 0.0:
                intents.append(
                    OrderIntent(
                        symbol=sym,
                        side="sell",
                        target_notional=held_qty * quote.bid_price,
                        order_type="limit",
                        quote=quote,
                        strategy_name=self.name,
                        reason=f"sma{self.fast}<{self.slow}",
                        is_risk_reducing=True,
                    )
                )
        return intents
