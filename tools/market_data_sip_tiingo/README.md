# Tool #1 — Market Data: Alpaca Free Historical SIP (`>15 min`) + Tiingo EOD/Delisted

## Separation Guarantee
Zero dependency on any other tool in `tools/`. Outputs immutable `quant_core.core.models.Bar` and `Quote` records.

## Data Terms & Free-Tier Boundaries
- **Alpaca Historical SIP (`alpaca_sip.py`):** Free Basic plan grants consolidated SIP NBBO quotes & bars strictly older than `15 minutes` (`enforce_free_sip_delay=True` clamps `end_utc <= now - 16 min`). Real-time live SIP requires paid Algo Trader Plus (`$99/mo`).
- **Tiingo EOD (`tiingo_eod.py`):** Starter (`$0/mo`) allows up to `500` unique symbols/month, `50` req/hr, `1,000` req/day, including 30+ years history, delisted stocks, raw OHLCV, `adjClose`, `splitFactor`, and `divCash`.
