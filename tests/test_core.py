"""Tests for quant_core barebones core kernel, runner, and read-only dashboard."""

from __future__ import annotations

import ast
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from quant_core.core.broker import PaperBroker
from quant_core.core.config import BaseConfig
from quant_core.core.models import AlertEvent, Bar, OrderIntent, Quote
from quant_core.core.risk import RiskGuard
from quant_core.core.sessions import MarketSession, SessionInfo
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
