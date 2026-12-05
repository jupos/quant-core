"""Configuration for quant_core with isolated local data directory defaults."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class BaseConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Strictly isolated local data directory by default
    base_data_dir: Path = Field(default=Path("./data"))
    execution_mode: Literal["local_sim"] = "local_sim"
    initial_cash: float = 100_000.0
    symbols: list[str] = Field(default_factory=lambda: ["SPY", "QQQ", "AAPL", "MSFT", "NVDA"])

    # Deterministic RiskGuard parameters
    max_position_pct: float = 0.10
    max_gross_exposure_pct: float = 1.0
    min_cash_reserve_pct: float = 0.05
    max_daily_loss_pct: float = 0.02
    max_spread_bps_core: float = 35.0
    max_spread_bps_extended: float = 45.0
    max_quote_age_sec_core: float = 120.0
    max_quote_age_sec_extended: float = 300.0
    buy_slippage_buffer_bps: float = 2.0

    # Optional external tool credentials (consumed only inside tools/*)
    alpaca_api_key: str = ""
    alpaca_secret_key: str = ""
    tiingo_api_key: str = ""
    ntfy_base_url: str = ""
    ntfy_topic: str = "quant-core-alerts"
    ntfy_token: str = ""
    sec_edgar_user_agent: str = "QuantCoreResearch/0.1 (ops@example.com)"
    openfigi_api_key: str = ""

    @property
    def db_path(self) -> Path:
        return self.base_data_dir / "db" / "quant_core.duckdb"

    @property
    def snapshot_path(self) -> Path:
        return self.base_data_dir / "db" / "dashboard_snapshot.json"

    @property
    def cache_dir(self) -> Path:
        return self.base_data_dir / "cache"

    @property
    def reports_dir(self) -> Path:
        return self.base_data_dir / "reports"

    def ensure_dirs(self) -> None:
        for p in (self.base_data_dir, self.db_path.parent, self.cache_dir, self.reports_dir):
            p.mkdir(parents=True, exist_ok=True)
