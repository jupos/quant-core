"""Standalone self-hosted ntfy alert sink (gracefully no-ops if unconfigured)."""

from __future__ import annotations

import logging

import httpx

from quant_core.core.models import AlertEvent

log = logging.getLogger(__name__)


class NtfyNotifier:
    def __init__(
        self,
        base_url: str,
        topic: str = "quant-core-alerts",
        token: str = "",
        timeout: float = 5.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.topic = topic.strip("/")
        self.token = token
        self.timeout = timeout

    @property
    def enabled(self) -> bool:
        return bool(self.base_url and self.topic)

    def send(self, event: AlertEvent) -> bool:
        if not self.enabled:
            return False
        headers = {
            "Title": event.title,
            "Priority": event.priority,
        }
        if event.tags:
            headers["Tags"] = ",".join(event.tags)
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        url = f"{self.base_url}/{self.topic}"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, content=event.message.encode("utf-8"), headers=headers)
                return 200 <= resp.status_code < 300
        except Exception as exc:
            log.warning("ntfy delivery failed (%s): %s", url, exc)
            return False
