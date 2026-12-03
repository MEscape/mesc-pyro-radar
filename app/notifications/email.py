"""Gmail-SMTP (optionaler Fallback) mit App-Passwort. Keine eigene Domain nötig."""
from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage

from app.notifications.base import Notification, Notifier, NotifyError


class EmailNotifier(Notifier):
    name = "email"
    fallback_only = True

    def __init__(self, address: str, app_password: str, to: str = "", host: str = "smtp.gmail.com",
                 port: int = 465, smtp_factory=None):
        self.address, self.password, self.to = address, app_password, to or address
        self.host, self.port = host, port
        self._factory = smtp_factory or (lambda h, p: smtplib.SMTP_SSL(h, p, timeout=25, context=ssl.create_default_context()))

    def is_configured(self) -> bool:
        return bool(self.address and self.password)

    def send(self, n: Notification) -> None:
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = n.title[:200], self.address, self.to
        body = (n.long_message or n.full_text()) + (f"\n\n{n.click_url}" if n.click_url and n.click_url not in n.message else "")
        msg.set_content(body)
        try:
            with self._factory(self.host, self.port) as s:
                s.login(self.address, self.password)
                s.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            raise NotifyError(f"E-Mail fehlgeschlagen ({type(exc).__name__})") from None
