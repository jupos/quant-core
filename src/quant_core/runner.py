"""Minimal cycle orchestrator wiring Core + optional separated Tools via Protocols."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from quant_core.core.broker import PaperBroker
from quant_core.core.config import BaseConfig
from quant_core.core.models import AlertEvent, Bar, Fill, Quote
from quant_core.core.protocols import AlertSink, Strategy
from quant_core.core.risk import RiskGuard
from quant_core.core.sessions import SessionInfo, get_session_info
from quant_core.core.storage import BaseStore


def run_cycle(
    config: BaseConfig,
    store: BaseStore,
    strategy: Strategy,
    bars_by_symbol: dict[str, list[Bar]],
    quotes_by_symbol: dict[str, Quote],
    alert_sink: AlertSink | None = None,
    session_info: SessionInfo | None = None,
) -> dict[str, Any]:
    """Execute one pure deterministic cycle: Strategy -> RiskGuard -> PaperBroker -> Snapshot."""
    sinfo = session_info or get_session_info()
    risk = RiskGuard(config)
    broker = PaperBroker(config, store)

    all_bars = [b for rows in bars_by_symbol.values() for b in rows]
    store.upsert_bars(all_bars)
    store.upsert_quotes(list(quotes_by_symbol.values()))

    positions = store.get_positions()
    acct = broker.account_state(quotes_by_symbol, trade_date=sinfo.trade_date)
    intents = strategy.generate_intents(bars_by_symbol, quotes_by_symbol, positions, acct["equity"])
    ordered_intents = sorted(intents, key=lambda i: 0 if (i.is_risk_reducing or i.side == "sell") else 1)

    fills: list[Fill] = []
    for intent in ordered_intents:
        positions = store.get_positions()
        acct = broker.account_state(quotes_by_symbol, trade_date=sinfo.trade_date)
        sym_pos = positions.get(intent.symbol)
        sym_notional = abs(float(sym_pos["qty"])) * intent.quote.mid_price if sym_pos else 0.0
        gross_notional = sum(
            abs(float(p["qty"]))
            * (quotes_by_symbol[s].mid_price if s in quotes_by_symbol else float(p["avg_entry_price"]))
            for s, p in positions.items()
        )
        decision = risk.evaluate(
            intent=intent,
            session=sinfo,
            equity=acct["equity"],
            cash=acct["cash"],
            daily_pnl_pct=acct["daily_pnl_pct"],
            current_symbol_notional=sym_notional,
            gross_exposure_notional=gross_notional,
        )
        if not decision.approved and alert_sink and decision.reject_reason.startswith("stale_quote:"):
            alert_sink.send(
                AlertEvent(
                    title=f"Stale quote rejected ({intent.symbol})",
                    message=f"{intent.symbol} {intent.side} rejected: {decision.reject_reason}",
                    priority="high",
                    tags=("warning", "stale-quote"),
                )
            )
        fills.append(broker.execute(intent, decision, ts_utc=sinfo.ts_utc))

    acct = broker.account_state(quotes_by_symbol, trade_date=sinfo.trade_date)
    now_utc = sinfo.ts_utc if sinfo else datetime.now(timezone.utc)
    store.record_equity(now_utc, acct["cash"], acct["market_value"], acct["equity"])
    store.write_snapshot(config.snapshot_path, acct)
    return {"session": str(sinfo.session), "account": acct, "fills": fills}
