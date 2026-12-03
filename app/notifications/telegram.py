"""Telegram-Bot (optional): Bot-Token + Chat-ID."""
from __future__ import annotations

import requests

from app.notifications.base import Notification, Notifier, NotifyError
from app.utils.helpers import truncate


class TelegramNotifier(Notifier):
    name = "telegram"

    def __init__(self, token: str, chat_id: str, session: requests.Session | None = None):
        self.token, self.chat_id, self.session = token, chat_id, session or requests.Session()

    def is_configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def send(self, n: Notification) -> None:
        text = truncate(f"{n.title}\n\n{n.full_text()}", 4000)
        try:
            r = self.session.post(f"https://api.telegram.org/bot{self.token}/sendMessage",
                                  json={"chat_id": self.chat_id, "text": text, "disable_notification": n.priority <= 2},
                                  timeout=15)
        except requests.RequestException as exc:
            raise NotifyError(f"Telegram fehlgeschlagen ({type(exc).__name__})") from None
        if r.status_code != 200:
            raise NotifyError(f"Telegram fehlgeschlagen (HTTP {r.status_code})")
