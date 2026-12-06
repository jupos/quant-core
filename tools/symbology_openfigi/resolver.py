"""Standalone Bloomberg OpenFIGI v3 mapping client with local JSON caching.

Free API quotas:
- Anonymous: 25 req/min, max 10 jobs/request
- Free API key (`X-OPENFIGI-APIKEY`): 250 req/min, max 100 jobs/request
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx

from quant_core.core.storage import atomic_write_json

OPENFIGI_URL = "https://api.openfigi.com/v3/mapping"


class OpenFigiResolver:
    def __init__(
        self,
        api_key: str = "",
        cache_path: Path | None = None,
        timeout: float = 15.0,
        batch_delay_sec: float | None = None,
    ) -> None:
        self.api_key = api_key
        self.cache_path = cache_path
        self.timeout = timeout
        self.batch_delay_sec = (
            float(batch_delay_sec)
            if batch_delay_sec is not None
            else (0.25 if api_key else 2.5)
        )
        self._cache: dict[str, dict[str, Any]] = self._load_cache()

    def _load_cache(self) -> dict[str, dict[str, Any]]:
        if self.cache_path and self.cache_path.exists():
            try:
                return json.loads(self.cache_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _save_cache(self) -> None:
        if self.cache_path:
            atomic_write_json(self.cache_path, self._cache)

    def resolve_tickers(
        self,
        tickers: list[str],
        exch_code: str = "US",
        include_unlisted: bool = True,
    ) -> dict[str, dict[str, Any]]:
        normalized = [t.upper().strip() for t in tickers if t and t.strip()]
        missing = [t for t in normalized if t not in self._cache]
        if missing:
            batch_size = 100 if self.api_key else 10
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["X-OPENFIGI-APIKEY"] = self.api_key

            with httpx.Client(timeout=self.timeout, headers=headers) as client:
                for i in range(0, len(missing), batch_size):
                    if i > 0 and self.batch_delay_sec > 0:
                        time.sleep(self.batch_delay_sec)
                    chunk = missing[i : i + batch_size]
                    jobs = [
                        {
                            "idType": "TICKER",
                            "idValue": t,
                            "exchCode": exch_code,
                            "includeUnlistedEquities": include_unlisted,
                        }
                        for t in chunk
                    ]
                    resp = client.post(OPENFIGI_URL, json=jobs)
                    resp.raise_for_status()
                    parsed = self.parse_mapping_response(chunk, resp.json())
                    self._cache.update(parsed)
            self._save_cache()

        return {t: self._cache[t] for t in normalized if t in self._cache}

    @staticmethod
    def parse_mapping_response(
        tickers: list[str], response_rows: list[dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for ticker, item in zip(tickers, response_rows):
            matches = item.get("data") or []
            if not matches:
                continue
            # Prefer Common Stock / ETP primary US listing when multiple share classes appear
            preferred = next(
                (m for m in matches if m.get("securityType2") in {"Common Stock", "ETP", "Depositary Receipt"}),
                matches[0],
            )
            out[ticker] = {
                "ticker": ticker,
                "figi": preferred.get("figi"),
                "compositeFIGI": preferred.get("compositeFIGI"),
                "shareClassFIGI": preferred.get("shareClassFIGI"),
                "name": preferred.get("name"),
                "securityType2": preferred.get("securityType2"),
            }
        return out
