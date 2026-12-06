"""Barebones read-only FastAPI dashboard reading ONLY dashboard_snapshot.json (zero DB lock)."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from quant_core.core.config import BaseConfig

STATIC_DIR = Path(__file__).parent / "static"


def _read_snapshot_with_retry(path: Path, retries: int = 5) -> dict[str, Any]:
    """Read dashboard_snapshot.json with brief retry on transient Windows file-replace locks."""
    last_exc: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (PermissionError, OSError, json.JSONDecodeError) as exc:
            last_exc = exc
            if attempt < retries - 1:
                time.sleep(0.05 * (attempt + 1))
                continue
    assert last_exc is not None
    raise last_exc


def create_app(config: BaseConfig | None = None, stale_after_sec: float = 300.0) -> FastAPI:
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
                    "snapshot_age_sec": None,
                    "is_stale": True,
                }
            )
        try:
            data = _read_snapshot_with_retry(cfg.snapshot_path)
        except Exception as exc:
            return JSONResponse(
                {
                    "status": "error",
                    "error": f"snapshot_read_failed: {exc}",
                    "snapshot_age_sec": None,
                    "is_stale": True,
                },
                status_code=503,
            )

        age_sec: float | None = None
        gen_raw = data.get("generated_utc")
        if gen_raw:
            try:
                gen_dt = datetime.fromisoformat(str(gen_raw).replace("Z", "+00:00"))
                if gen_dt.tzinfo is None:
                    gen_dt = gen_dt.replace(tzinfo=timezone.utc)
                else:
                    gen_dt = gen_dt.astimezone(timezone.utc)
                age_sec = max(0.0, (datetime.now(timezone.utc) - gen_dt).total_seconds())
            except ValueError:
                age_sec = None
        if age_sec is None:
            try:
                age_sec = max(0.0, time.time() - cfg.snapshot_path.stat().st_mtime)
            except OSError:
                age_sec = None

        data["snapshot_age_sec"] = round(age_sec, 2) if age_sec is not None else None
        data["is_stale"] = bool(age_sec is None or age_sec > stale_after_sec)
        return JSONResponse(data)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "snapshot_exists": str(cfg.snapshot_path.exists()).lower()}

    return app
