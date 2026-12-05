# Tool #5 — Independent `NautilusTrader` (LGPL-3.0) L1 Verification Harness

## Separation Guarantee
Offline verification scaffold ONLY — zero imports from live runner or other tools. Install only in an isolated research environment when you are ready to run full L1 quote-tick backtests:
```bash
pip install -e ".[nautilus]"
```
Pair with Tool #1 (`tools/market_data_sip_tiingo`) historical SIP quotes exported via `export_quotes_to_parquet(...)`.
