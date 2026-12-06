"""Minimal local paper broker with conservative spread-crossing fills and zero-overdraft guard."""

from __future__ import annotations

import math
import uuid
from datetime import date, datetime, timezone

from quant_core.core.config import BaseConfig
from quant_core.core.models import Fill, OrderIntent, Quote, RiskDecision
from quant_core.core.sessions import get_session_info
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

    def account_state(self, quotes: dict[str, Quote], trade_date: date | None = None) -> dict[str, float]:
        positions = self.store.get_positions()
        mv = 0.0
        for sym, pos in positions.items():
            q = quotes.get(sym)
            mark = q.mid_price if q else float(pos["avg_entry_price"])
            mv += float(pos["qty"]) * mark
        equity = self.cash + mv
        td = trade_date or get_session_info().trade_date
        sod_equity = self.store.start_of_day_equity(td)
        base_equity = (
            sod_equity if (sod_equity is not None and sod_equity > 0) else self.config.initial_cash
        )
        daily_pnl_pct = (equity - base_equity) / base_equity if base_equity > 0 else 0.0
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

        if decision.enforced_order_type == "limit" and decision.limit_price is not None:
            if (intent.side == "buy" and fill_px > decision.limit_price) or (
                intent.side == "sell" and fill_px < decision.limit_price
            ):
                fill = Fill(
                    order_id=f"unf_{uuid.uuid4().hex[:10]}",
                    ts_utc=now,
                    symbol=intent.symbol,
                    side=intent.side,
                    qty=0.0,
                    fill_price=None,
                    status="unfilled_limit",
                    strategy_name=intent.strategy_name,
                    reason=f"limit_not_crossed:{fill_px}vs{decision.limit_price}",
                    spread_bps=intent.quote.spread_bps,
                )
                self.store.record_fill(fill)
                return fill

        qty = round(float(decision.approved_qty), 4)

        if intent.side == "buy":
            avail_cash = max(0.0, self.cash)
            max_afford = math.floor((avail_cash / fill_px) * 10_000.0) / 10_000.0 if fill_px > 0 else 0.0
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
        elif intent.side == "sell":
            cur_pos = self.store.get_positions().get(intent.symbol)
            cur_qty = float(cur_pos["qty"]) if cur_pos else 0.0
            if cur_qty <= 1e-6:
                fill = Fill(
                    order_id=f"rej_{uuid.uuid4().hex[:10]}",
                    ts_utc=now,
                    symbol=intent.symbol,
                    side=intent.side,
                    qty=0.0,
                    fill_price=None,
                    status="rejected",
                    strategy_name=intent.strategy_name,
                    reason="no_long_position_to_sell",
                    spread_bps=intent.quote.spread_bps,
                )
                self.store.record_fill(fill)
                return fill
            if qty > cur_qty or (intent.is_risk_reducing and abs(cur_qty - qty) <= 0.002):
                qty = round(cur_qty, 4)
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
                    reason="zero_qty",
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
        pos = self.store.get_position_raw(symbol) or {
            "qty": 0.0,
            "avg_entry_price": 0.0,
            "realized_pnl": 0.0,
        }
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
        elif cur_qty == 0.0 or (cur_qty > 0.0 and signed > 0.0) or (cur_qty < 0.0 and signed < 0.0):
            new_avg = ((abs(cur_qty) * cur_avg) + (qty * fill_px)) / abs(new_qty)
        else:
            closed = min(abs(cur_qty), qty)
            pnl_sign = 1.0 if cur_qty > 0.0 else -1.0
            realized += pnl_sign * (fill_px - cur_avg) * closed
            new_avg = cur_avg if abs(cur_qty) > qty else fill_px

        self.store.upsert_position(symbol, round(new_qty, 4), round(new_avg, 4), round(realized, 4), ts_utc)
