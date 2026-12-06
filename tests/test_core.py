"""Tests for quant_core barebones core kernel, runner, and read-only dashboard."""

from __future__ import annotations

import ast
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from quant_core.core.broker import PaperBroker
from quant_core.core.config import BaseConfig
from quant_core.core.models import AlertEvent, Bar, OrderIntent, Quote, RiskDecision
from quant_core.core.risk import RiskGuard
from quant_core.core.sessions import ET, MarketSession, SessionInfo, get_session_info
from quant_core.core.storage import BaseStore, atomic_write_json
from quant_core.dashboard.server import create_app
from quant_core.runner import run_cycle
from quant_core.strategies.example_sma import SimpleSmaStrategy


def _core_session(ts_utc: datetime | None = None) -> SessionInfo:
    ts = ts_utc or datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    return SessionInfo(ts, ts, date(2026, 12, 4), MarketSession.CORE, True, False, False)


def test_core_has_zero_imports_from_tools() -> None:
    """Hard architecture invariant: core kernel must never import from tools/*."""
    core_dir = Path(__file__).resolve().parents[1] / "src" / "quant_core" / "core"
    for py_file in core_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("tools"), f"{py_file} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("tools"), f"{py_file} imports {node.module}"


def test_atomic_write_json_retries_windows_permission_error(tmp_path: Path) -> None:
    target = tmp_path / "snapshot.json"
    orig_replace = Path.replace
    calls = {"n": 0}

    def flaky(self: Path, dst: Path) -> Path:
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError("[WinError 5] Access is denied")
        return orig_replace(self, dst)

    with patch.object(Path, "replace", flaky):
        atomic_write_json(target, {"ok": True})
    assert target.exists()
    assert calls["n"] == 3
    assert list(tmp_path.glob("*.tmp")) == []


def test_risk_and_broker_prevent_overdraft_and_reject_stale_quotes(tmp_path: Path) -> None:
    cfg = BaseConfig(
        base_data_dir=tmp_path,
        initial_cash=10_000.0,
        min_cash_reserve_pct=0.0,
        max_position_pct=1.0,
        max_gross_exposure_pct=1.0,
        max_quote_age_sec_core=120.0,
        buy_slippage_buffer_bps=2.0,
    )
    now = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    sinfo = _core_session(now)
    risk = RiskGuard(cfg)

    stale_q = Quote("SPY", now - timedelta(seconds=300), 599.9, 600.0, 100, 100, "test")
    stale_intent = OrderIntent("SPY", "buy", 10_000.0, "market", stale_q, "test")
    dec_stale = risk.evaluate(stale_intent, sinfo, equity=10_000.0, cash=10_000.0)
    assert dec_stale.approved is False
    assert dec_stale.reject_reason.startswith("stale_quote:")

    fresh_q = Quote("SPY", now - timedelta(seconds=5), 599.9, 600.0, 100, 100, "test")
    fresh_intent = OrderIntent("SPY", "buy", 10_000.0, "market", fresh_q, "test")
    with BaseStore(cfg.db_path) as store:
        broker = PaperBroker(cfg, store)
        dec_ok = risk.evaluate(fresh_intent, sinfo, equity=10_000.0, cash=broker.cash)
        assert dec_ok.approved is True
        fill = broker.execute(fresh_intent, dec_ok, ts_utc=now)
        assert fill.status == "filled"
        assert broker.cash >= 0.0


def test_end_to_end_cycle_and_dashboard_snapshot(tmp_path: Path) -> None:
    cfg = BaseConfig(base_data_dir=tmp_path, initial_cash=50_000.0)
    now = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    sinfo = _core_session(now)

    # Construct 60 rising daily bars so SMA20 > SMA50 triggers a clean buy intent
    bars = [
        Bar(
            symbol="SPY",
            ts_utc=datetime(2026, 10, 1, 21, 0, tzinfo=timezone.utc) + timedelta(days=i),
            trade_date=date(2026, 10, 1) + timedelta(days=i),
            open=500.0 + i,
            high=501.0 + i,
            low=499.0 + i,
            close=500.0 + i,
            volume=1_000_000.0,
            source="synthetic",
        )
        for i in range(60)
    ]
    quotes = {"SPY": Quote("SPY", now - timedelta(seconds=3), 559.95, 560.05, 200, 200, "test")}

    alerts: list[AlertEvent] = []

    class DummySink:
        def send(self, event: AlertEvent) -> bool:
            alerts.append(event)
            return True

    with BaseStore(cfg.db_path) as store:
        res = run_cycle(
            config=cfg,
            store=store,
            strategy=SimpleSmaStrategy(fast=20, slow=50, target_weight=0.10),
            bars_by_symbol={"SPY": bars},
            quotes_by_symbol=quotes,
            alert_sink=DummySink(),
            session_info=sinfo,
        )
    assert len(res["fills"]) == 1
    assert res["fills"][0].status == "filled"
    assert cfg.snapshot_path.exists()

    client = TestClient(create_app(cfg))
    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["snapshot_exists"] == "true"

    r_snap = client.get("/api/snapshot")
    assert r_snap.status_code == 200
    body = r_snap.json()
    assert len(body["positions"]) == 1
    assert body["positions"][0]["symbol"] == "SPY"
    assert body["account"]["cash"] >= 0.0
    assert body["is_stale"] is False
    assert isinstance(body["snapshot_age_sec"], (int, float))


def test_runner_executes_sells_before_buys_and_uses_mid_price(tmp_path: Path) -> None:
    cfg = BaseConfig(
        base_data_dir=tmp_path,
        initial_cash=10_000.0,
        min_cash_reserve_pct=0.0,
        max_position_pct=1.0,
        max_gross_exposure_pct=1.0,
    )
    now = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    sinfo = _core_session(now)
    q_spy = Quote("SPY", now - timedelta(seconds=2), 99.85, 100.15, 100, 100, "test")
    q_qqq = Quote("QQQ", now - timedelta(seconds=2), 199.9, 200.1, 100, 100, "test")

    with BaseStore(cfg.db_path) as store:
        # Seed a fully-invested SPY position (100 shares @ $100 = $10,000, cash = $0)
        broker = PaperBroker(cfg, store)
        buy_seed = OrderIntent("SPY", "buy", 10_000.0, "market", q_spy, "seed")
        dec_seed = RiskGuard(cfg).evaluate(buy_seed, sinfo, equity=10_000.0, cash=10_000.0)
        seed_fill = broker.execute(buy_seed, dec_seed, ts_utc=now - timedelta(minutes=5))
        assert seed_fill.status == "filled"

        # Strategy emits BUY QQQ *before* SELL SPY — runner must stably sort sells first
        class BuyThenSellStrategy:
            name = "buy_then_sell"

            def generate_intents(self, bars_by_symbol, quotes_by_symbol, positions, equity):
                held = float(positions["SPY"]["qty"])
                return [
                    OrderIntent("QQQ", "buy", 5_000.0, "limit", q_qqq, self.name, reason="rotate_in"),
                    OrderIntent(
                        "SPY", "sell", held * q_spy.mid_price, "limit", q_spy, self.name, reason="rotate_out"
                    ),
                ]

        captured_notionals: list[tuple[str, float]] = []
        orig_eval = RiskGuard.evaluate

        def spy_eval(self_rg, *args, **kwargs):
            captured_notionals.append((kwargs["intent"].symbol, kwargs["current_symbol_notional"]))
            return orig_eval(self_rg, *args, **kwargs)

        with patch.object(RiskGuard, "evaluate", spy_eval):
            res = run_cycle(
                config=cfg,
                store=store,
                strategy=BuyThenSellStrategy(),
                bars_by_symbol={},
                quotes_by_symbol={"SPY": q_spy, "QQQ": q_qqq},
                session_info=sinfo,
            )

    assert len(res["fills"]) == 2
    assert res["fills"][0].symbol == "SPY"
    assert res["fills"][0].side == "sell"
    assert res["fills"][0].status == "filled"
    assert res["fills"][1].symbol == "QQQ"
    assert res["fills"][1].side == "buy"
    assert res["fills"][1].status == "filled"
    # Verify SPY sym_notional used mid_price (100.0), not bid_price (99.85)
    spy_sym, spy_notional = captured_notionals[0]
    assert spy_sym == "SPY"
    assert abs(spy_notional - seed_fill.qty * q_spy.mid_price) < 1e-4


def test_risk_guard_sell_inference_finite_guards_limit_buffer_and_min_exit(tmp_path: Path) -> None:
    cfg = BaseConfig(
        base_data_dir=tmp_path,
        initial_cash=10_000.0,
        min_cash_reserve_pct=0.0,
        max_position_pct=1.0,
        max_gross_exposure_pct=1.0,
        max_quote_age_sec_core=60.0,
        buy_slippage_buffer_bps=2.0,
    )
    now = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    sinfo = _core_session(now)
    risk = RiskGuard(cfg)

    fresh_q = Quote("SPY", now - timedelta(seconds=2), 100.0, 100.02, 100, 100, "test")
    stale_q = Quote("SPY", now - timedelta(seconds=600), 100.0, 100.02, 100, 100, "test")

    # 1. Flat sell rejected with no_long_position_to_sell
    flat_sell = OrderIntent("SPY", "sell", 500.0, "limit", fresh_q, "test")
    dec_flat = risk.evaluate(flat_sell, sinfo, equity=10_000.0, cash=10_000.0, current_symbol_notional=0.0)
    assert dec_flat.approved is False
    assert dec_flat.reject_reason == "no_long_position_to_sell"

    # 2. Sell with held position infers effective_risk_reducing even when is_risk_reducing=False:
    #    passes stale quote & daily loss kill switch, caps notional to current_symbol_notional,
    #    allows small exit ($5.0 >= $1.0), and applies sell clearance buffer.
    small_sell = OrderIntent("SPY", "sell", 500.0, "limit", stale_q, "test", is_risk_reducing=False)
    dec_small = risk.evaluate(
        small_sell, sinfo, equity=10_000.0, cash=5_000.0, daily_pnl_pct=-0.05, current_symbol_notional=5.0
    )
    assert dec_small.approved is True
    assert dec_small.approved_qty == round(5.0 / 100.0, 4)
    assert dec_small.limit_price == round(100.0 * (1.0 - 2.0 / 10_000.0), 4)

    # Below $1.0 risk-reducing exit is rejected
    tiny_sell = OrderIntent("SPY", "sell", 0.5, "limit", fresh_q, "test", is_risk_reducing=True)
    dec_tiny = risk.evaluate(tiny_sell, sinfo, equity=10_000.0, cash=5_000.0, current_symbol_notional=0.5)
    assert dec_tiny.approved is False
    assert dec_tiny.reject_reason == "below_min_notional_or_capped"

    # 3. Non-finite guards
    bad_q = Quote("SPY", now, float("nan"), 100.0, 10, 10, "test")
    assert risk.evaluate(OrderIntent("SPY", "buy", 1_000.0, "limit", bad_q, "t"), sinfo, 10_000.0, 10_000.0).reject_reason == "invalid_quote"
    assert risk.evaluate(OrderIntent("SPY", "buy", 1_000.0, "limit", fresh_q, "t"), sinfo, float("nan"), 10_000.0).reject_reason == "non_finite_input"
    assert risk.evaluate(OrderIntent("SPY", "buy", float("inf"), "limit", fresh_q, "t"), sinfo, 10_000.0, 10_000.0).reject_reason == "non_finite_input"

    # 4. Limit buy clearance buffer fills cleanly against PaperBroker 1bp slippage and reserves cash safely
    buy_lim = OrderIntent("SPY", "buy", 10_000.0, "limit", fresh_q, "test")
    dec_buy = risk.evaluate(buy_lim, sinfo, equity=10_000.0, cash=10_000.0)
    assert dec_buy.approved is True
    expected_lim = round(100.02 * (1.0 + 2.0 / 10_000.0), 4)
    assert dec_buy.limit_price == expected_lim
    assert dec_buy.approved_qty * expected_lim <= 10_000.0 + 1e-6

    with BaseStore(cfg.db_path) as store:
        broker = PaperBroker(cfg, store, slippage_bps=1.0)
        fill = broker.execute(buy_lim, dec_buy, ts_utc=now)
        assert fill.status == "filled"
        assert broker.cash >= 0.0


def test_broker_start_of_day_daily_pnl_and_limit_enforcement(tmp_path: Path) -> None:
    cfg = BaseConfig(base_data_dir=tmp_path, initial_cash=100_000.0)
    now = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    q = Quote("SPY", now, 100.0, 100.0, 100, 100, "test")

    with BaseStore(cfg.db_path) as store:
        broker = PaperBroker(cfg, store, slippage_bps=1.0)
        # Fallback to initial_cash when no equity snapshots exist
        acct0 = broker.account_state({"SPY": q}, trade_date=date(2026, 12, 4))
        assert acct0["daily_pnl_pct"] == 0.0

        # Record prior day's closing equity at 120,000 -> today's equity (100,000) is -16.6667% daily PnL
        store.record_equity(datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc), 120_000.0, 0.0, 120_000.0)
        acct1 = broker.account_state({"SPY": q}, trade_date=date(2026, 12, 4))
        assert round(acct1["daily_pnl_pct"], 4) == round((100_000.0 - 120_000.0) / 120_000.0, 4)

        # Unfilled limit buy (fill_px = 100.01 > limit_price 100.0)
        buy_intent = OrderIntent("SPY", "buy", 1_000.0, "limit", q, "test")
        tight_buy_dec = RiskDecision(True, "", 10.0, "limit", limit_price=100.0)
        f_buy = broker.execute(buy_intent, tight_buy_dec, ts_utc=now)
        assert f_buy.status == "unfilled_limit"
        assert f_buy.fill_price is None
        assert f_buy.qty == 0.0

        # Unfilled limit sell (fill_px = 99.99 < limit_price 100.0)
        sell_intent = OrderIntent("SPY", "sell", 1_000.0, "limit", q, "test", is_risk_reducing=True)
        tight_sell_dec = RiskDecision(True, "", 10.0, "limit", limit_price=100.0)
        f_sell = broker.execute(sell_intent, tight_sell_dec, ts_utc=now)
        assert f_sell.status == "unfilled_limit"
        assert f_sell.fill_price is None


def test_broker_cash_sell_clamps_realized_pnl_and_short_accounting(tmp_path: Path) -> None:
    cfg = BaseConfig(base_data_dir=tmp_path, initial_cash=10_000.0)
    now = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    q100 = Quote("SPY", now, 100.0, 100.0, 100, 100, "test")
    q110 = Quote("SPY", now + timedelta(minutes=1), 110.0, 110.0, 100, 100, "test")
    q105 = Quote("SPY", now + timedelta(minutes=2), 105.0, 105.0, 100, 100, "test")

    with BaseStore(cfg.db_path) as store:
        broker = PaperBroker(cfg, store, slippage_bps=0.0)

        # 1. Negative-cash bypass must be blocked
        broker.cash = -50.0
        buy_dec = RiskDecision(True, "", 10.0, "market", None)
        f_neg = broker.execute(OrderIntent("SPY", "buy", 1_000.0, "market", q100, "t"), buy_dec, ts_utc=now)
        assert f_neg.status == "rejected"
        assert f_neg.reason == "insufficient_cash_after_slippage"
        broker.cash = 10_000.0

        # 2. Flat sell rejected
        sell_dec = RiskDecision(True, "", 5.0, "market", None)
        f_flat = broker.execute(OrderIntent("SPY", "sell", 500.0, "market", q100, "t"), sell_dec, ts_utc=now)
        assert f_flat.status == "rejected"
        assert f_flat.reason == "no_long_position_to_sell"

        # 3. Buy 10 @ 100, sell 12 @ 110 -> clamped to 10, realized_pnl = +100.0, preserved on re-entry!
        f_b1 = broker.execute(OrderIntent("SPY", "buy", 1_000.0, "market", q100, "t"), buy_dec, ts_utc=now)
        assert f_b1.status == "filled"
        overshoot_sell_dec = RiskDecision(True, "", 12.0, "market", None)
        f_s1 = broker.execute(
            OrderIntent("SPY", "sell", 1_200.0, "market", q110, "t", is_risk_reducing=True),
            overshoot_sell_dec,
            ts_utc=now + timedelta(minutes=1),
        )
        assert f_s1.status == "filled"
        assert f_s1.qty == 10.0
        assert store.get_positions() == {}
        raw_flat = store.get_position_raw("SPY")
        assert raw_flat is not None
        assert raw_flat["qty"] == 0.0
        assert raw_flat["realized_pnl"] == 100.0

        # Re-enter 5 @ 105 -> cumulative realized_pnl still 100.0
        f_b2 = broker.execute(
            OrderIntent("SPY", "buy", 525.0, "market", q105, "t"),
            RiskDecision(True, "", 5.0, "market", None),
            ts_utc=now + timedelta(minutes=2),
        )
        assert f_b2.status == "filled"
        pos_re = store.get_positions()["SPY"]
        assert pos_re["qty"] == 5.0
        assert pos_re["avg_entry_price"] == 105.0
        assert pos_re["realized_pnl"] == 100.0

        # 4. Short-position average-entry & PnL sign in _apply_fill
        broker._apply_fill("QQQ", "sell", 10.0, 100.0, now)
        broker._apply_fill("QQQ", "sell", 10.0, 120.0, now + timedelta(seconds=1))
        short_pos = store.get_positions()["QQQ"]
        assert short_pos["qty"] == -20.0
        assert short_pos["avg_entry_price"] == 110.0
        assert short_pos["realized_pnl"] == 0.0

        # Partial short cover: buy 5 @ 90 -> profit = (110 - 90) * 5 = +100.0
        broker._apply_fill("QQQ", "buy", 5.0, 90.0, now + timedelta(seconds=2))
        short_pos2 = store.get_positions()["QQQ"]
        assert short_pos2["qty"] == -15.0
        assert short_pos2["avg_entry_price"] == 110.0
        assert short_pos2["realized_pnl"] == 100.0

        # Full short cover: buy 15 @ 100 -> additional profit = (110 - 100) * 15 = +150.0 -> total +250.0
        broker._apply_fill("QQQ", "buy", 15.0, 100.0, now + timedelta(seconds=3))
        assert "QQQ" not in store.get_positions()
        short_flat = store.get_position_raw("QQQ")
        assert short_flat is not None
        assert short_flat["realized_pnl"] == 250.0


def test_storage_newest_500_equity_curve_and_json_nan_sanitization(tmp_path: Path) -> None:
    cfg = BaseConfig(base_data_dir=tmp_path)
    base_ts = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    with BaseStore(cfg.db_path) as store:
        for i in range(520):
            store.record_equity(base_ts + timedelta(minutes=i), 100_000.0 + i, 0.0, 100_000.0 + i)
        store.write_snapshot(cfg.snapshot_path, {"cash": 100_519.0, "market_value": 0.0, "equity": 100_519.0})

    snap = json.loads(cfg.snapshot_path.read_text(encoding="utf-8"))
    curve = snap["equity_curve"]
    assert len(curve) == 500
    assert curve[0]["equity"] == 100_020.0
    assert curve[-1]["equity"] == 100_519.0

    # Sanitize NaN/Inf recursively with allow_nan=False
    bad_path = tmp_path / "sanitized.json"
    atomic_write_json(
        bad_path,
        {"a": float("nan"), "b": [1.0, float("inf"), float("-inf")], "nested": {"x": float("nan")}},
    )
    raw_text = bad_path.read_text(encoding="utf-8")
    assert "NaN" not in raw_text
    assert "Infinity" not in raw_text
    parsed = json.loads(raw_text)
    assert parsed == {"a": None, "b": [1.0, None, None], "nested": {"x": None}}


def test_sessions_overnight_trade_date_rolls_to_t_plus_1() -> None:
    # Sunday 2026-12-06 21:30 ET -> Monday 2026-12-07 trade_date
    sun_2130 = datetime(2026, 12, 6, 21, 30, tzinfo=ET).astimezone(timezone.utc)
    s_sun = get_session_info(sun_2130)
    assert s_sun.session == MarketSession.OVERNIGHT
    assert s_sun.is_tradable is True
    assert s_sun.trade_date == date(2026, 12, 7)

    # Monday 2026-12-07 22:00 ET -> Tuesday 2026-12-08 trade_date
    mon_2200 = datetime(2026, 12, 7, 22, 0, tzinfo=ET).astimezone(timezone.utc)
    s_mon = get_session_info(mon_2200)
    assert s_mon.session == MarketSession.OVERNIGHT
    assert s_mon.trade_date == date(2026, 12, 8)

    # Tuesday 2026-12-08 01:00 ET -> same-day Tuesday 2026-12-08 trade_date
    tue_0100 = datetime(2026, 12, 8, 1, 0, tzinfo=ET).astimezone(timezone.utc)
    s_tue = get_session_info(tue_0100)
    assert s_tue.session == MarketSession.OVERNIGHT
    assert s_tue.trade_date == date(2026, 12, 8)

    # Monday 2026-12-07 19:30 ET (afterhours, UTC date is Dec 8) -> trade_date still Dec 7
    mon_1930 = datetime(2026, 12, 7, 19, 30, tzinfo=ET).astimezone(timezone.utc)
    s_ah = get_session_info(mon_1930)
    assert s_ah.session == MarketSession.AFTERHOURS
    assert s_ah.trade_date == date(2026, 12, 7)


def test_dashboard_snapshot_age_retry_and_index_html_hardening(tmp_path: Path) -> None:
    cfg = BaseConfig(base_data_dir=tmp_path, initial_cash=50_000.0)
    client = TestClient(create_app(cfg, stale_after_sec=60.0))

    # Empty state when snapshot missing
    r_empty = client.get("/api/snapshot")
    assert r_empty.status_code == 200
    assert r_empty.json()["is_stale"] is True
    assert r_empty.json()["snapshot_age_sec"] is None

    # Stale snapshot (generated 1 hour ago) + transient Windows read lock retry
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    atomic_write_json(
        cfg.snapshot_path,
        {
            "generated_utc": old_ts,
            "account": {"cash": 50_000.0, "market_value": 0.0, "equity": 50_000.0},
            "positions": [],
            "recent_fills": [],
            "equity_curve": [],
        },
    )
    orig_read_text = Path.read_text
    attempts = {"n": 0}

    def flaky_read(self: Path, *args, **kwargs) -> str:
        if self == cfg.snapshot_path:
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise PermissionError("[WinError 5] Sharing violation")
        return orig_read_text(self, *args, **kwargs)

    with patch.object(Path, "read_text", flaky_read):
        r_stale = client.get("/api/snapshot")
    assert r_stale.status_code == 200
    assert attempts["n"] == 3
    body = r_stale.json()
    assert body["is_stale"] is True
    assert body["snapshot_age_sec"] >= 3500.0

    # Verify index.html hardening (XSS escaping, dedup/sort, error handling, stale badge)
    r_html = client.get("/")
    assert r_html.status_code == 200
    html_text = r_html.text
    assert "function escHtml" in html_text
    assert "escHtml(p.symbol)" in html_text
    assert "escHtml(f.reason" in html_text
    assert "stale-badge" in html_text
    assert "if (!res.ok)" in html_text
    assert "byTime.set" in html_text


def test_example_sma_sorts_unsorted_bars_by_ts_utc() -> None:
    now = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    # Rising chronologically: SMA20 > SMA50 -> should emit BUY even when bars arrive reversed
    bars_asc = [
        Bar(
            symbol="SPY",
            ts_utc=datetime(2026, 10, 1, 21, 0, tzinfo=timezone.utc) + timedelta(days=i),
            trade_date=date(2026, 10, 1) + timedelta(days=i),
            open=500.0 + i,
            high=501.0 + i,
            low=499.0 + i,
            close=500.0 + i,
            volume=1_000_000.0,
            source="synthetic",
        )
        for i in range(60)
    ]
    bars_reversed = list(reversed(bars_asc))
    quotes = {"SPY": Quote("SPY", now, 559.95, 560.05, 100, 100, "test")}
    strat = SimpleSmaStrategy(fast=20, slow=50, target_weight=0.10)
    intents = strat.generate_intents({"SPY": bars_reversed}, quotes, positions={}, equity=100_000.0)
    assert len(intents) == 1
    assert intents[0].side == "buy"
    assert intents[0].symbol == "SPY"
