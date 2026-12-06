"""Offline unit & isolation tests for all 6 strictly separated tool modules."""

from __future__ import annotations

import ast
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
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


def test_tool1_alpaca_sip_pagination_and_session_trade_date() -> None:
    sip = AlpacaHistoricalSipClient("k", "s", enforce_free_sip_delay=False)
    start = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)
    end = datetime(2026, 12, 8, 4, 0, tzinfo=timezone.utc)

    # Multi-page quotes pagination + max_pages safety cap
    p1_q = MagicMock()
    p1_q.json.return_value = {
        "quotes": {"SPY": [{"t": "2026-12-07T15:00:00Z", "bp": 599.0, "ap": 599.1}]},
        "next_page_token": "tok_page_2",
    }
    p2_q = MagicMock()
    p2_q.json.return_value = {
        "quotes": {"SPY": [{"t": "2026-12-07T15:01:00Z", "bp": 599.2, "ap": 599.3}]},
        "next_page_token": None,
    }
    with patch("tools.market_data_sip_tiingo.alpaca_sip.httpx.Client") as mock_cls:
        mock_get = mock_cls.return_value.__enter__.return_value.get
        mock_get.side_effect = [p1_q, p2_q]
        quotes = sip.fetch_historical_quotes(["SPY"], start, end, max_pages=5)
    assert len(quotes) == 2
    assert mock_get.call_count == 2
    assert mock_get.call_args_list[1].kwargs["params"]["page_token"] == "tok_page_2"

    # Multi-page bars pagination + session trade_date convention (afterhours vs overnight T+1)
    p1_b = MagicMock()
    p1_b.json.return_value = {
        "bars": {
            # Mon 2026-12-07 19:30 ET = 2026-12-08 00:30 UTC -> trade_date must be Dec 7 (afterhours)
            "SPY": [{"t": "2026-12-08T00:30:00Z", "o": 600, "h": 601, "l": 599, "c": 600.5, "v": 1000}]
        },
        "next_page_token": "bar_tok_2",
    }
    p2_b = MagicMock()
    p2_b.json.return_value = {
        "bars": {
            # Mon 2026-12-07 21:30 ET = 2026-12-08 02:30 UTC -> trade_date must be Dec 8 (overnight T+1)
            "SPY": [{"t": "2026-12-08T02:30:00Z", "o": 601, "h": 602, "l": 600, "c": 601.5, "v": 500}]
        },
        "next_page_token": None,
    }
    with patch("tools.market_data_sip_tiingo.alpaca_sip.httpx.Client") as mock_cls:
        mock_get = mock_cls.return_value.__enter__.return_value.get
        mock_get.side_effect = [p1_b, p2_b]
        bars = sip.fetch_bars(["SPY"], start, end, max_pages=5)
    assert len(bars) == 2
    assert bars[0].trade_date == date(2026, 12, 7)
    assert bars[1].trade_date == date(2026, 12, 8)

    # max_pages=1 safety cap stops after page 1 even when next_page_token is present
    with patch("tools.market_data_sip_tiingo.alpaca_sip.httpx.Client") as mock_cls:
        mock_get = mock_cls.return_value.__enter__.return_value.get
        mock_get.side_effect = [p1_b, p2_b]
        capped = sip.fetch_bars(["SPY"], start, end, max_pages=1)
    assert len(capped) == 1
    assert mock_get.call_count == 1


def test_tool3_edgar_datetime_input_and_scans_beyond_100() -> None:
    # datetime filing_date handled cleanly before date check
    raw = [
        {
            "symbol": "AAPL",
            "form": "8-K",
            "filing_date": datetime(2023, 4, 23, 14, 30, tzinfo=timezone.utc),
            "items": ["1.03"],
        }
    ]
    pit = PitEdgarClient.filter_point_in_time(raw, as_of_date=date(2023, 5, 1), lookback_days=30)
    assert len(pit) == 1
    assert pit[0]["filing_date"] == date(2023, 4, 23)
    assert pit[0]["distress_flag"] is True

    # Scans beyond 100 recent filings and breaks once fdate < start
    forms = ["S-8"] * 120 + ["8-K"] + ["8-K"] * 20
    dates = ["2023-05-15"] * 120 + ["2023-04-20"] + ["2023-01-01"] * 20
    items = [[] for _ in range(120)] + [["3.01"]] + [[] for _ in range(20)]
    acc = [f"000-{i:04d}" for i in range(len(forms))]

    tickers_resp = MagicMock()
    tickers_resp.json.return_value = {"0": {"ticker": "AAPL", "cik_str": 320193}}
    sub_resp = MagicMock(status_code=200)
    sub_resp.json.return_value = {
        "filings": {
            "recent": {"form": forms, "filingDate": dates, "items": items, "accessionNumber": acc}
        }
    }
    client = PitEdgarClient("QuantCoreTest/0.1 ops@example.com")
    with (
        patch.object(client, "_pace"),
        patch("tools.filings_edgar.pit_edgar.httpx.Client") as mock_cls,
    ):
        mock_cls.return_value.__enter__.return_value.get.side_effect = [tickers_resp, sub_resp]
        events = client.fetch_pit_events(["AAPL"], as_of_date=date(2023, 5, 1), lookback_days=30)
    assert len(events) == 1
    assert events[0]["filing_date"] == date(2023, 4, 20)
    assert events[0]["distress_flag"] is True


def test_tool4_openfigi_atomic_cache_and_batch_pacing(tmp_path: Path) -> None:
    cache_file = tmp_path / "openfigi_cache.json"
    tickers = [f"T{i:02d}" for i in range(12)]  # 2 batches when anonymous (10 + 2)
    resolver = OpenFigiResolver(api_key="", cache_path=cache_file, batch_delay_sec=0.01)

    def fake_post(url, json=None):
        resp = MagicMock()
        resp.json.return_value = [
            {
                "data": [
                    {
                        "figi": f"FIGI_{job['idValue']}",
                        "compositeFIGI": f"COMP_{job['idValue']}",
                        "shareClassFIGI": f"SC_{job['idValue']}",
                        "name": job["idValue"],
                        "securityType2": "Common Stock",
                    }
                ]
            }
            for job in json
        ]
        return resp

    with (
        patch("tools.symbology_openfigi.resolver.time.sleep") as mock_sleep,
        patch("tools.symbology_openfigi.resolver.httpx.Client") as mock_cls,
    ):
        mock_cls.return_value.__enter__.return_value.post.side_effect = fake_post
        resolved = resolver.resolve_tickers(tickers)

    assert len(resolved) == 12
    assert mock_sleep.call_count == 1
    assert cache_file.exists()
    assert list(tmp_path.glob("*.tmp")) == []
    saved = json.loads(cache_file.read_text(encoding="utf-8"))
    assert saved["T00"]["figi"] == "FIGI_T00"
    assert saved["T11"]["figi"] == "FIGI_T11"


def test_tool5_nautilus_naive_ts_utc_normalized_to_utc(tmp_path: Path) -> None:
    pq = tmp_path / "l1_naive_vs_aware.parquet"
    naive_ts = datetime(2026, 12, 4, 15, 0, 0)
    aware_ts = datetime(2026, 12, 4, 15, 0, 0, tzinfo=timezone.utc)
    export_quotes_to_parquet(
        [
            Quote("SPY", naive_ts, 599.9, 600.0, 10, 10, "test"),
            Quote("SPY", aware_ts, 599.9, 600.0, 10, 10, "test"),
        ],
        pq,
    )
    df = pd.read_parquet(pq)
    assert len(df) == 2
    assert int(df.iloc[0]["ts_event_ns"]) == int(df.iloc[1]["ts_event_ns"])


def test_tool6_quantstats_html_fallback_escapes_title(tmp_path: Path) -> None:
    exporter = OfflineTearsheetExporter()
    rets = {date(2026, 11, 2) + timedelta(days=i): 0.001 for i in range(5)}
    with patch.object(OfflineTearsheetExporter, "has_quantstats", return_value=False):
        out = exporter.generate(rets, tmp_path / "xss.html", title="<script>alert(1)</script>")
    html_text = out.read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text
