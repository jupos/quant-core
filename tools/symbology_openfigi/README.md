# Tool #4 — Bloomberg OpenFIGI Permanent Symbology

## Separation Guarantee
Implements `quant_core.core.protocols.SymbologyResolver`. Maps mutable tickers to immutable `compositeFIGI` and `shareClassFIGI` identifiers with local JSON caching so historical backtests never suffer ticker-reuse collisions.
