"""Barebones deterministic RiskGuard with quote-age staleness gate & zero-overdraft cash buffer."""

from __future__ import annotations

import math
from datetime import timezone
from typing import Literal

from quant_core.core.config import BaseConfig
from quant_core.core.models import OrderIntent, RiskDecision
from quant_core.core.sessions import MarketSession, SessionInfo


class RiskGuard:
    def __init__(self, config: BaseConfig) -> None:
        self.config = config

    def evaluate(
        self,
        intent: OrderIntent,
        session: SessionInfo,
        equity: float,
        cash: float,
        daily_pnl_pct: float = 0.0,
        current_symbol_notional: float = 0.0,
        gross_exposure_notional: float = 0.0,
    ) -> RiskDecision:
        if not session.is_tradable:
            return self._reject(f"session_not_tradable:{session.session}")

        q = intent.quote
        if (
            not math.isfinite(q.bid_price)
            or not math.isfinite(q.ask_price)
            or q.bid_price <= 0
            or q.ask_price <= 0
            or q.ask_price < q.bid_price
        ):
            return self._reject("invalid_quote")

        if not all(
            math.isfinite(v)
            for v in (
                equity,
                cash,
                daily_pnl_pct,
                current_symbol_notional,
                gross_exposure_notional,
                intent.target_notional,
            )
        ):
            return self._reject("non_finite_input")

        if intent.side == "sell" and current_symbol_notional <= 1e-6:
            return self._reject("no_long_position_to_sell")

        effective_risk_reducing = intent.is_risk_reducing or (
            intent.side == "sell" and current_symbol_notional > 1e-6
        )

        # Quote-age staleness gate (never blocks risk-reducing exits)
        if not effective_risk_reducing:
            q_ts = q.ts_utc.replace(tzinfo=timezone.utc) if q.ts_utc.tzinfo is None else q.ts_utc.astimezone(timezone.utc)
            age_sec = (session.ts_utc - q_ts).total_seconds()
            max_age = (
                self.config.max_quote_age_sec_core
                if session.session == MarketSession.CORE
                else self.config.max_quote_age_sec_extended
            )
            if max_age > 0 and age_sec > max_age:
                return self._reject(f"stale_quote:{int(age_sec)}s>{int(max_age)}s")

            max_spread = (
                self.config.max_spread_bps_core
                if session.session == MarketSession.CORE
                else self.config.max_spread_bps_extended
            )
            if q.spread_bps > max_spread:
                return self._reject(f"spread_too_wide:{q.spread_bps:.1f}bps>{max_spread:.1f}bps")

            if daily_pnl_pct <= -self.config.max_daily_loss_pct:
                return self._reject(f"daily_loss_kill_switch:{daily_pnl_pct:.4f}")

        if equity <= 0:
            return self._reject("non_positive_equity")

        notional = abs(intent.target_notional)
        if intent.side == "sell":
            notional = min(notional, abs(current_symbol_notional))
        if not effective_risk_reducing:
            pos_room = max(0.0, equity * self.config.max_position_pct - abs(current_symbol_notional))
            gross_room = max(0.0, equity * self.config.max_gross_exposure_pct - abs(gross_exposure_notional))
            caps = [notional, pos_room, gross_room]
            if intent.side == "buy":
                spendable = max(0.0, cash - equity * self.config.min_cash_reserve_pct)
                caps.append(spendable)
            notional = min(caps)

        if notional < (1.0 if effective_risk_reducing else 100.0):
            return self._reject("below_min_notional_or_capped")

        enforced_type: Literal["market", "limit"] = (
            "limit" if session.requires_limit_only else intent.order_type
        )
        ref_price = q.ask_price if intent.side == "buy" else q.bid_price
        buf = max(0.0, self.config.buy_slippage_buffer_bps) / 10_000.0
        slip_mult = 1.0 + buf

        if enforced_type == "limit":
            limit_price = (
                round(ref_price * (1.0 + buf), 4)
                if intent.side == "buy"
                else round(ref_price * (1.0 - buf), 4)
            )
            if limit_price <= 0:
                return self._reject("invalid_limit_price")
        else:
            limit_price = None

        if intent.side == "buy":
            reserve_px = max(limit_price, ref_price * slip_mult) if limit_price is not None else ref_price * slip_mult
            qty = math.floor((notional / reserve_px) * 10_000.0) / 10_000.0
        else:
            qty = round(notional / ref_price, 4)

        if qty <= 0:
            return self._reject("zero_qty")

        return RiskDecision(
            approved=True,
            reject_reason="",
            approved_qty=qty,
            enforced_order_type=enforced_type,
            limit_price=limit_price,
        )

    @staticmethod
    def _reject(reason: str) -> RiskDecision:
        return RiskDecision(
            approved=False,
            reject_reason=reason,
            approved_qty=0.0,
            enforced_order_type="limit",
            limit_price=None,
        )
