"""Standalone offline QuantStats (Apache-2.0) tearsheet generator with zero-dep HTML fallback."""

from __future__ import annotations

import html
import math
from datetime import date
from pathlib import Path

import pandas as pd


class OfflineTearsheetExporter:
    @staticmethod
    def has_quantstats() -> bool:
        try:
            import quantstats  # noqa: F401
            return True
        except ImportError:
            return False

    def generate(
        self,
        returns_by_date: dict[date, float],
        output_html: Path,
        benchmark_by_date: dict[date, float] | None = None,
        title: str = "Quant Core — Tearsheet",
    ) -> Path:
        output_html.parent.mkdir(parents=True, exist_ok=True)
        idx = pd.to_datetime(sorted(returns_by_date.keys()))
        ret_s = pd.Series([returns_by_date[d.date()] for d in idx], index=idx, dtype=float)
        bench_s = None
        if benchmark_by_date:
            b_idx = pd.to_datetime(sorted(benchmark_by_date.keys()))
            bench_s = pd.Series([benchmark_by_date[d.date()] for d in b_idx], index=b_idx, dtype=float)

        if self.has_quantstats():
            try:
                import quantstats as qs

                qs.reports.html(ret_s, benchmark=bench_s, output=str(output_html), title=title)
                if output_html.exists():
                    return output_html
            except Exception:
                # Fall through to clean deterministic offline HTML summary on plotting/Python 3.12 issues
                pass

        stats = self.compute_core_metrics(ret_s)
        bench_stats = self.compute_core_metrics(bench_s) if bench_s is not None and not bench_s.empty else None
        safe_title = html.escape(title)
        rows = "".join(
            f"<tr><td>{html.escape(str(k))}</td><td>{html.escape(str(v))}</td>"
            f"<td>{html.escape(str(bench_stats[k])) if bench_stats else '-'}</td></tr>"
            for k, v in stats.items()
        )
        html_doc = (
            f"<!doctype html><html><head><meta charset='utf-8'><title>{safe_title}</title>"
            "<style>body{font-family:system-ui;background:#0f1117;color:#e6edf3;padding:24px}"
            "table{border-collapse:collapse;width:480px}th,td{padding:8px 12px;border:1px solid #30363d;text-align:left}</style>"
            f"</head><body><h1>{safe_title}</h1>"
            "<table><thead><tr><th>Metric</th><th>Strategy</th><th>Benchmark</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></body></html>"
        )
        output_html.write_text(html_doc, encoding="utf-8")
        return output_html

    @staticmethod
    def compute_core_metrics(returns: pd.Series) -> dict[str, str]:
        clean = returns.dropna()
        if clean.empty:
            return {"Total Return": "0.00%", "Ann. Sharpe": "0.00", "Max Drawdown": "0.00%", "Observations": "0"}
        eq = (1.0 + clean).cumprod()
        total_ret = float(eq.iloc[-1] - 1.0)
        dd = (eq / eq.cummax()) - 1.0
        max_dd = float(dd.min())
        std = float(clean.std(ddof=1)) if len(clean) > 1 else 0.0
        sharpe = (float(clean.mean()) / std) * math.sqrt(252.0) if std > 1e-12 else 0.0
        return {
            "Total Return": f"{total_ret * 100:.2f}%",
            "Ann. Sharpe": f"{sharpe:.2f}",
            "Max Drawdown": f"{max_dd * 100:.2f}%",
            "Observations": str(len(clean)),
        }
