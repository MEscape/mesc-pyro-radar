"""Provider-Auswahl und Versand: nur konfigurierte Provider; Fehler eines Providers stoppen nichts."""
from __future__ import annotations

import logging

from app.config import Env
from app.notifications.base import Notification, Notifier, NotifyError
from app.notifications.discord import DiscordNotifier
from app.notifications.email import EmailNotifier
from app.notifications.ntfy import NtfyNotifier
from app.notifications.telegram import TelegramNotifier
from app.utils.logging import redact

log = logging.getLogger("radar.notify")


def build_providers(env: Env) -> list[Notifier]:
    all_p: list[Notifier] = [
        NtfyNotifier(env.ntfy_topic, env.ntfy_server, env.ntfy_token),
        TelegramNotifier(env.telegram_bot_token, env.telegram_chat_id),
        DiscordNotifier(env.discord_webhook_url),
        EmailNotifier(env.smtp_email, env.smtp_app_password, env.email_to),
    ]
    active = [p for p in all_p if p.is_configured()]
    if env.notify_providers:
        active = [p for p in active if p.name in env.notify_providers]
        for p in active:
            p.fallback_only = False          # explizit gewählt => regulär senden
    if env.email_always:
        for p in active:
            if p.name == "email":
                p.fallback_only = False
    return active


class NotificationManager:
    def __init__(self, providers: list[Notifier], dry_run: bool = False):
        self.providers, self.dry_run = providers, dry_run

    @property
    def names(self) -> list[str]:
        return [p.name for p in self.providers]

    def send(self, n: Notification) -> list[str]:
        """Sendet an alle Push-Provider; Fallback-Provider (E-Mail) nur, wenn kein Push gelang. Gibt erfolgreiche Namen zurück."""
        if self.dry_run:
            log.info("[DRY_RUN] würde senden: %s", n.title)
            return ["dry-run"]
        ok: list[str] = []
        for p in [p for p in self.providers if not p.fallback_only]:
            try:
                p.send(n)
                ok.append(p.name)
            except NotifyError as exc:
                log.error("%s: %s", p.name, redact(str(exc)))
            except Exception as exc:  # noqa: BLE001
                log.error("%s: unerwarteter Fehler (%s)", p.name, type(exc).__name__)
        if not ok:
            for p in [p for p in self.providers if p.fallback_only]:
                try:
                    p.send(n)
                    ok.append(p.name)
                except NotifyError as exc:
                    log.error("%s: %s", p.name, redact(str(exc)))
                except Exception as exc:  # noqa: BLE001
                    log.error("%s: unerwarteter Fehler (%s)", p.name, type(exc).__name__)
        return ok
