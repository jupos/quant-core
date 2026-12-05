# Tool #6 — Offline `QuantStats` (Apache-2.0) Tearsheet Exporter

## Separation Guarantee
Implements `quant_core.core.protocols.TearsheetExporter`. Uses `quantstats` when installed (`pip install -e ".[analytics]"`) and falls back to a zero-dependency deterministic HTML report if `quantstats` is absent or hits Python 3.12 plotting issues.
