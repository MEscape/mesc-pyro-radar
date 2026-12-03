"""Discord-Webhook (optional). Erwähnungen (@everyone etc.) sind deaktiviert – gescrapter Text darf nie pingen."""
from __future__ import annotations

import requests

from app.notifications.base import Notification, Notifier, NotifyError
from app.utils.helpers import truncate

_COLORS = {5: 0xE74C3C, 4: 0xE67E22, 3: 0xF1C40F, 2: 0x95A5A6, 1: 0x7F8C8D}


class DiscordNotifier(Notifier):
    name = "discord"

    def __init__(self, webhook_url: str, session: requests.Session | None = None):
        self.url, self.session = webhook_url, session or requests.Session()

    def is_configured(self) -> bool:
        return self.url.startswith("https://discord.com/api/webhooks/") or self.url.startswith("https://discordapp.com/api/webhooks/")

    def send(self, n: Notification) -> None:
        embed = {"title": truncate(n.title, 250), "description": truncate(n.full_text(), 3800),
                 "color": _COLORS.get(n.priority, 0xF1C40F)}
        if n.click_url:
            embed["url"] = n.click_url
        try:
            r = self.session.post(self.url, json={"embeds": [embed], "allowed_mentions": {"parse": []}}, timeout=15)
        except requests.RequestException as exc:
            raise NotifyError(f"Discord fehlgeschlagen ({type(exc).__name__})") from None
        if r.status_code not in (200, 204):
            raise NotifyError(f"Discord fehlgeschlagen (HTTP {r.status_code})")
