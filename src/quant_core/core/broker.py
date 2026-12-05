"""Minimal local paper broker with conservative spread-crossing fills and zero-overdraft guard."""

from __future__ import annotations

import math
import uuid
from datetime import datetime, timezone

from quant_core.core.config import BaseConfig
from quant_core.core.models import Fill, OrderIntent, Quote, RiskDecision
from quant_core.core.storage import BaseStore


class PaperBroker:
    def __init__(self, config: BaseConfig, store: BaseStore, slippage_bps: float = 1.0) -> None:
        self.config = config
        self.store = store
        self.slippage_bps = float(slippage_bps)
        self.cash = self._reconstruct_cash()

    def _reconstruct_cash(self) -> float:
        net_flow = self.store.net_filled_cashflow()
        return round(self.config.initial_cash + net_flow, 4)

    def account_state(self, quotes: dict[str, Quote]) -> dict[str, float]:
        positions = self.store.get_positions()
        mv = 0.0
        for sym, pos in positions.items():
            q = quotes.get(sym)
            mark = q.mid_price if q else float(pos["avg_entry_price"])
            mv += float(pos["qty"]) * mark
        equity = self.cash + mv
        daily_pnl_pct = (
            (equity - self.config.initial_cash) / self.config.initial_cash
            if self.config.initial_cash > 0
            else 0.0
        )
        return {
            "cash": round(self.cash, 4),
            "market_value": round(mv, 4),
            "equity": round(equity, 4),
            "daily_pnl_pct": round(daily_pnl_pct, 6),
        }

    def execute(self, intent: OrderIntent, decision: RiskDecision, ts_utc: datetime | None = None) -> Fill:
        now = ts_utc or datetime.now(timezone.utc)
        if not decision.approved:
            fill = Fill(
                order_id=f"rej_{uuid.uuid4().hex[:10]}",
                ts_utc=now,
                symbol=intent.symbol,
                side=intent.side,
                qty=0.0,
                fill_price=None,
                status="rejected",
                strategy_name=intent.strategy_name,
                reason=decision.reject_reason,
                spread_bps=intent.quote.spread_bps,
            )
            self.store.record_fill(fill)
            return fill

        slip = self.slippage_bps / 10_000.0
        raw_px = (
            intent.quote.ask_price * (1.0 + slip)
            if intent.side == "buy"
            else intent.quote.bid_price * (1.0 - slip)
        )
        fill_px = round(raw_px, 4)
        qty = round(float(decision.approved_qty), 4)

        if intent.side == "buy" and self.cash >= 0.0:
            max_afford = math.floor((self.cash / fill_px) * 10_000.0) / 10_000.0
            qty = min(qty, max(0.0, max_afford))
            if qty <= 0.0:
                fill = Fill(
                    order_id=f"rej_{uuid.uuid4().hex[:10]}",
                    ts_utc=now,
                    symbol=intent.symbol,
                    side=intent.side,
                    qty=0.0,
                    fill_price=None,
                    status="rejected",
                    strategy_name=intent.strategy_name,
                    reason="insufficient_cash_after_slippage",
                    spread_bps=intent.quote.spread_bps,
                )
                self.store.record_fill(fill)
                return fill

        self._apply_fill(intent.symbol, intent.side, qty, fill_px, now)
        fill = Fill(
            order_id=f"sim_{uuid.uuid4().hex[:10]}",
            ts_utc=now,
            symbol=intent.symbol,
            side=intent.side,
            qty=qty,
            fill_price=fill_px,
            status="filled",
            strategy_name=intent.strategy_name,
            reason=intent.reason,
            spread_bps=intent.quote.spread_bps,
        )
        self.store.record_fill(fill)
        return fill

    def _apply_fill(self, symbol: str, side: str, qty: float, fill_px: float, ts_utc: datetime) -> None:
        pos = self.store.get_positions().get(
            symbol, {"qty": 0.0, "avg_entry_price": 0.0, "realized_pnl": 0.0}
        )
        cur_qty = float(pos["qty"])
        cur_avg = float(pos["avg_entry_price"])
        realized = float(pos["realized_pnl"])

        signed = qty if side == "buy" else -qty
        self.cash = round(self.cash - signed * fill_px, 4)
        new_qty = cur_qty + signed

        if abs(new_qty) < 0.001:
            realized += (fill_px - cur_avg) * cur_qty
            new_qty = 0.0
            new_avg = 0.0
        elif cur_qty == 0 or (cur_qty > 0 and signed > 0):
            new_avg = ((abs(cur_qty) * cur_avg) + (qty * fill_px)) / abs(new_qty)
        else:
            closed = min(abs(cur_qty), qty)
            realized += (fill_px - cur_avg) * closed
            new_avg = cur_avg if abs(cur_qty) > qty else fill_px

        self.store.upsert_position(symbol, round(new_qty, 4), round(new_avg, 4), round(realized, 4), ts_utc)
