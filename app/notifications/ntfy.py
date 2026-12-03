"""ntfy-Push (primär). Sendet JSON an den Server (UTF-8-sicher, keine Header-Probleme)."""
from __future__ import annotations

import time

import requests

from app.notifications.base import Notification, Notifier, NotifyError, check_topic
from app.utils.helpers import truncate, truncate_bytes


class NtfyNotifier(Notifier):
    name = "ntfy"

    def __init__(self, topic: str, server: str = "https://ntfy.sh", token: str = "",
                 session: requests.Session | None = None, sleep=time.sleep):
        self.topic, self.server, self.token = topic, server.rstrip("/"), token
        self.session, self._sleep = session or requests.Session(), sleep

    def is_configured(self) -> bool:
        return bool(self.topic)

    def payload(self, n: Notification) -> dict:
        p: dict = {"topic": self.topic, "title": truncate(n.title, 200),
                   "message": truncate_bytes(n.message, 3900), "priority": max(1, min(5, n.priority)),
                   "tags": n.tags[:5]}
        if n.click_url:
            p["click"] = n.click_url
            acts = [{"action": "view", "label": "Öffnen", "url": n.click_url, "clear": True}]
            acts += [{"action": "view", "label": label[:30], "url": url} for label, url in n.actions]
            p["actions"] = acts[:3]                      # ntfy erlaubt höchstens 3 Buttons
        return p

    def send(self, n: Notification) -> None:
        ok, why = check_topic(self.topic)
        if not ok:
            raise NotifyError(f"ntfy-Topic abgelehnt: {why}")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        last = "unbekannt"
        for attempt in range(3):
            try:
                r = self.session.post(self.server, json=self.payload(n), headers=headers, timeout=15)
            except requests.RequestException as exc:
                last = type(exc).__name__          # kein exc-Text: könnte die URL/Topic enthalten
            else:
                if r.status_code == 200:
                    return
                last = f"HTTP {r.status_code}"
                if r.status_code in (400, 401, 403, 404, 413):
                    break
            if attempt < 2:
                self._sleep(2 ** attempt * 1.5)
        raise NotifyError(f"ntfy fehlgeschlagen ({last})")
