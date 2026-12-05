# Tool #2 — Self-Hosted `ntfy` Private Alerts (Apache-2.0 / GPLv2)

## Separation Guarantee
Implements `quant_core.core.protocols.AlertSink`. Completely standalone; gracefully no-ops when `NTFY_BASE_URL` is blank.

## Privacy & Setup
Run privately on localhost or your Tailscale IP so trading errors, heartbeat stalls, and stale-quote alerts never touch a third-party broker:
```bash
docker compose -f tools/alerts_ntfy/docker-compose.yml up -d
```
