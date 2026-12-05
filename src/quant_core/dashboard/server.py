"""Barebones read-only FastAPI dashboard reading ONLY dashboard_snapshot.json (zero DB lock)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from quant_core.core.config import BaseConfig

STATIC_DIR = Path(__file__).parent / "static"


def create_app(config: BaseConfig | None = None) -> FastAPI:
    cfg = config or BaseConfig()
    app = FastAPI(title="Quant Core — Modular Dashboard", version="0.1.0")
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/snapshot")
    def snapshot() -> JSONResponse:
        if not cfg.snapshot_path.exists():
            return JSONResponse(
                {
                    "status": "empty",
                    "account": {"cash": cfg.initial_cash, "market_value": 0.0, "equity": cfg.initial_cash},
                    "positions": [],
                    "recent_fills": [],
                    "equity_curve": [],
                }
            )
        data: dict[str, Any] = json.loads(cfg.snapshot_path.read_text(encoding="utf-8"))
        return JSONResponse(data)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "snapshot_exists": str(cfg.snapshot_path.exists()).lower()}

    return app
