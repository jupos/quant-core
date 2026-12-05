# Tool #3 — Point-in-Time SEC EDGAR (`edgartools` MIT + Official `data.sec.gov`)

## Separation Guarantee
Implements `quant_core.core.protocols.FilingsSource`. Enforces strict `filing_date <= as_of_date` zero-lookahead filtering and SEC Fair Access rate limiting (`<= 8 req/sec`). Flags 8-K distress items (`1.03` bankruptcy, `3.01` delisting notice, `2.04` debt trigger).

Install optional full XBRL/Form-4 parser when ready:
```bash
pip install -e ".[edgar]"
```
