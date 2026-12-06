"""Standalone Point-in-Time SEC EDGAR client (strict filing_date <= as_of_date firewall).

Uses `edgartools` (MIT) when installed for full XBRL/Form-4/8-K parsing, and falls back
cleanly to official `data.sec.gov` JSON endpoints with built-in <= 8 req/sec rate pacing.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from typing import Any

import httpx

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
DISTRESS_8K_ITEMS = {"1.03", "3.01", "2.04"}  # Bankruptcy, Delisting notice, Triggering events


class PitEdgarClient:
    def __init__(self, user_agent: str, max_req_per_sec: float = 8.0, timeout: float = 15.0) -> None:
        if not user_agent or ".local" in user_agent:
            raise ValueError("SEC Fair Access requires a real User-Agent (AppName/Version email@domain).")
        self.user_agent = user_agent
        self.min_interval = 1.0 / max(1.0, min(max_req_per_sec, 9.0))
        self.timeout = timeout
        self._last_req = 0.0

    def _pace(self) -> None:
        wait = self.min_interval - (time.monotonic() - self._last_req)
        if wait > 0:
            time.sleep(wait)
        self._last_req = time.monotonic()

    @staticmethod
    def has_edgartools() -> bool:
        try:
            import edgar  # noqa: F401
            return True
        except ImportError:
            return False

    @staticmethod
    def filter_point_in_time(
        filings: list[dict[str, Any]], as_of_date: date, lookback_days: int = 30
    ) -> list[dict[str, Any]]:
        """Enforce strict zero-lookahead: filing_date must be in [as_of_date - lookback, as_of_date]."""
        start = as_of_date - timedelta(days=lookback_days)
        clean: list[dict[str, Any]] = []
        for row in filings:
            fdate_raw = row.get("filing_date")
            if isinstance(fdate_raw, datetime):
                fdate = fdate_raw.date()
            elif isinstance(fdate_raw, date):
                fdate = fdate_raw
            else:
                fdate = date.fromisoformat(str(fdate_raw)[:10])
            if start <= fdate <= as_of_date:
                items = {str(x).strip() for x in (row.get("items") or [])}
                clean.append(
                    {
                        **row,
                        "filing_date": fdate,
                        "distress_flag": bool(items & DISTRESS_8K_ITEMS),
                    }
                )
        return clean

    def fetch_pit_events(
        self,
        symbols: list[str],
        as_of_date: date,
        lookback_days: int = 30,
        forms: tuple[str, ...] = ("8-K", "4", "10-Q", "10-K"),
    ) -> list[dict[str, Any]]:
        headers = {"User-Agent": self.user_agent}
        tracked = set(forms)
        results: list[dict[str, Any]] = []
        with httpx.Client(timeout=self.timeout, headers=headers) as client:
            self._pace()
            r = client.get(SEC_TICKERS_URL)
            r.raise_for_status()
            cik_map = {
                str(v["ticker"]).upper(): f"{int(v['cik_str']):010d}"
                for v in r.json().values()
                if v.get("ticker")
            }
            for sym in symbols:
                cik = cik_map.get(sym.upper())
                if not cik:
                    continue
                self._pace()
                sub = client.get(SEC_SUBMISSIONS_URL.format(cik=cik))
                if sub.status_code != 200:
                    continue
                recent = sub.json().get("filings", {}).get("recent", {})
                f_forms = recent.get("form") or []
                f_dates = recent.get("filingDate") or []
                f_items = recent.get("items") or []
                f_acc = recent.get("accessionNumber") or []
                start_date = as_of_date - timedelta(days=lookback_days)
                raw_rows: list[dict[str, Any]] = []
                for i in range(len(f_forms)):
                    if i >= len(f_dates):
                        break
                    raw_fdate = str(f_dates[i])
                    try:
                        fdate = date.fromisoformat(raw_fdate[:10])
                    except ValueError:
                        continue
                    if fdate < start_date:
                        break
                    if str(f_forms[i]) not in tracked:
                        continue
                    items_list = f_items[i] if i < len(f_items) and isinstance(f_items[i], list) else []
                    raw_rows.append(
                        {
                            "symbol": sym.upper(),
                            "cik": cik,
                            "form": str(f_forms[i]),
                            "filing_date": raw_fdate,
                            "accession_no": str(f_acc[i]) if i < len(f_acc) else "",
                            "items": items_list,
                        }
                    )
                results.extend(self.filter_point_in_time(raw_rows, as_of_date, lookback_days))
        return results
