# `quant-core`

A barebones, strictly modular Python trading base with **clean separation between the deterministic core kernel and every external data, alert, filings, symbology, verification, and analytics tool**.

- **Zero lock-in:** `src/quant_core/core/` has **zero imports** from `tools/*`, and no tool imports another tool (enforced via AST unit tests).
- **Safe defaults:** Windows-safe atomic snapshot writes with retry/backoff, quote-age staleness gate in `RiskGuard`, slippage-buffered zero-overdraft buy sizing, and UTC-safe daily bar dates.
- **Pluggable optional extras:** Core stays minimal; install only the external integrations you want via `pyproject.toml` extras.

## Architecture

```text
src/quant_core/
├── core/         # Frozen models, Protocols, 23/5 session clock, RiskGuard, PaperBroker, DuckDB + atomic JSON
├── strategies/   # Clean slate (example_sma.py reference strategy)
├── dashboard/    # Barebones read-only FastAPI + local TradingView Lightweight Charts (zero DB locks)
├── runner.py     # Minimal Strategy -> RiskGuard -> PaperBroker -> Snapshot cycle
└── cli.py        # init | status | serve-ui

tools/            # Strictly separated, standalone, swappable external tools:
├── market_data_sip_tiingo/   # #1 Alpaca >15m free historical SIP + Tiingo EOD/delisted/corporate actions
├── alerts_ntfy/              # #2 Self-hosted private ntfy Docker Compose + alert sink
├── filings_edgar/            # #3 Point-in-time SEC EDGAR (edgartools / data.sec.gov, <=8 req/s)
├── symbology_openfigi/       # #4 Bloomberg OpenFIGI permanent compositeFIGI / shareClassFIGI resolver
├── verifier_nautilus/        # #5 Offline NautilusTrader L1 verification Parquet export + drag summary
└── analytics_quantstats/     # #6 Offline QuantStats benchmark HTML tearsheet (+ zero-dep fallback)
```

## Quickstart

```bash
# 1. Copy config template (fill only keys for tools you enable)
cp .env.example .env

# 2. Initialize local ./data DuckDB + dashboard snapshot
PYTHONPATH=src:. python -m quant_core.cli init

# 3. Launch barebones read-only dashboard (default http://127.0.0.1:8777)
PYTHONPATH=src:. python -m quant_core.cli serve-ui

# 4. Run full offline unit & architecture-isolation tests
pytest -v
```

## Optional Per-Tool Extras

```bash
pip install -e ".[sip]"        # alpaca-py (Apache-2.0)
pip install -e ".[edgar]"      # edgartools (MIT)
pip install -e ".[nautilus]"   # nautilus_trader (LGPL-3.0, offline verifier only)
pip install -e ".[analytics]"  # quantstats (Apache-2.0)
```

## License & Third-Party Notices

- `quant-core` is licensed under the [MIT License](LICENSE).
- Bundles TradingView Lightweight Charts (`src/quant_core/dashboard/static/lightweight-charts.standalone.production.js`) under the Apache-2.0 License.
- External data providers (Alpaca, Tiingo, SEC EDGAR, OpenFIGI) are subject to their respective first-party terms of service and free-tier quotas.
