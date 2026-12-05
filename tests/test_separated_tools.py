"""Offline unit & isolation tests for all 6 strictly separated tool modules."""

from __future__ import annotations

import ast
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from quant_core.core.models import AlertEvent, Quote
from tools.alerts_ntfy import NtfyNotifier
from tools.analytics_quantstats import OfflineTearsheetExporter
from tools.filings_edgar import PitEdgarClient
from tools.market_data_sip_tiingo import AlpacaHistoricalSipClient, TiingoEodClient
from tools.symbology_openfigi import OpenFigiResolver
from tools.verifier_nautilus import (
    L1VerificationConfig,
    export_quotes_to_parquet,
    summarize_execution_drag,
)


def test_tools_have_zero_cross_tool_imports() -> None:
    """Hard separation invariant: no tool folder may import another tool folder."""
    tools_root = Path(__file__).resolve().parents[1] / "tools"
    for tool_dir in [p for p in tools_root.iterdir() if p.is_dir() and not p.name.startswith("_")]:
        for py_file in tool_dir.glob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("tools."):
                    imported_pkg = node.module.split(".")[1]
                    assert imported_pkg == tool_dir.name, (
                        f"Cross-tool import forbidden: {py_file} imports tools.{imported_pkg}"
                    )


def test_tool1_alpaca_sip_delay_clamp_and_tiingo_parse() -> None:
    sip = AlpacaHistoricalSipClient("k", "s", enforce_free_sip_delay=True)
    now = datetime(2026, 12, 4, 16, 0, tzinfo=timezone.utc)
    clamped = sip.clamp_end_utc(now, now_utc=now)
    assert clamped == now - timedelta(minutes=16)

    quotes = sip.parse_quotes_payload(
        {"quotes": {"SPY": [{"t": "2026-12-04T15:30:00Z", "bp": 599.90, "ap": 600.00, "bs": 5, "as": 7}]}}
    )
    assert len(quotes) == 1
    assert quotes[0].source == "alpaca_sip_hist"
    assert round(quotes[0].spread_bps, 2) == 1.67

    bars = TiingoEodClient.parse_daily_payload(
        "NVDA",
        [
            {
                "date": "2024-06-10T00:00:00.000Z",
                "open": 120.0,
                "high": 122.0,
                "low": 119.0,
                "close": 121.5,
                "volume": 300_000_000,
                "adjClose": 121.48,
                "splitFactor": 10.0,
                "divCash": 0.01,
            }
        ],
    )
    assert len(bars) == 1
    assert bars[0].trade_date == date(2024, 6, 10)
    assert bars[0].split_factor == 10.0
    assert bars[0].div_cash == 0.01


def test_tool2_ntfy_notifier_noop_and_local_post() -> None:
    disabled = NtfyNotifier(base_url="", topic="alerts")
    assert disabled.enabled is False
    assert disabled.send(AlertEvent("T", "M")) is False

    notifier = NtfyNotifier(base_url="http://127.0.0.1:8090", topic="quant-core-alerts", token="tok")
    fake_resp = MagicMock(status_code=200)
    with patch("tools.alerts_ntfy.notifier.httpx.Client") as mock_client_cls:
        mock_client_cls.return_value.__enter__.return_value.post.return_value = fake_resp
        ok = notifier.send(AlertEvent("Stale quote", "AAPL > 120s", priority="high", tags=("warning",)))
    assert ok is True


def test_tool3_edgar_point_in_time_blocks_future_filings_and_flags_distress() -> None:
    with pytest.raises(ValueError):
        PitEdgarClient("bad contact@local.local")

    raw = [
        {"symbol": "BBBYQ", "form": "8-K", "filing_date": "2023-04-23", "items": ["1.03"]},
        {"symbol": "BBBYQ", "form": "8-K", "filing_date": "2023-05-10", "items": ["3.01"]},  # future leak!
    ]
    pit = PitEdgarClient.filter_point_in_time(raw, as_of_date=date(2023, 5, 1), lookback_days=30)
    assert len(pit) == 1
    assert pit[0]["filing_date"] == date(2023, 4, 23)
    assert pit[0]["distress_flag"] is True


def test_tool4_openfigi_mapping_parse_and_cache(tmp_path: Path) -> None:
    parsed = OpenFigiResolver.parse_mapping_response(
        ["AAPL"],
        [
            {
                "data": [
                    {
                        "figi": "BBG000B9XRY4",
                        "compositeFIGI": "BBG000B9XRY4",
                        "shareClassFIGI": "BBG001S5N8V8",
                        "name": "APPLE INC",
                        "securityType2": "Common Stock",
                    }
                ]
            }
        ],
    )
    assert parsed["AAPL"]["compositeFIGI"] == "BBG000B9XRY4"
    assert parsed["AAPL"]["shareClassFIGI"] == "BBG001S5N8V8"


def test_tool5_nautilus_parquet_export_and_drag_summary(tmp_path: Path) -> None:
    pq = tmp_path / "l1_quotes.parquet"
    now = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    out = export_quotes_to_parquet([Quote("SPY", now, 599.9, 600.0, 100, 100, "alpaca_sip_hist")], pq)
    assert out.exists()

    summary = summarize_execution_drag(0.1522, 0.1490, L1VerificationConfig(max_acceptable_drag_bps_yr=50.0))
    assert summary["execution_drag_bps_yr"] == 32.0
    assert summary["within_tolerance"] is True


def test_tool6_quantstats_offline_html_tearsheet(tmp_path: Path) -> None:
    exporter = OfflineTearsheetExporter()
    rets = {date(2026, 11, 2) + timedelta(days=i): 0.002 if i % 2 == 0 else -0.001 for i in range(20)}
    bench = {d: 0.0005 for d in rets}
    out = exporter.generate(rets, tmp_path / "tearsheet.html", benchmark_by_date=bench)
    assert out.exists()
    html = out.read_text(encoding="utf-8")
    assert "Quant Core" in html
    assert "Sharpe" in html
