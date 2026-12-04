"""Logging mit automatischer Maskierung von Secrets (API-Keys, ntfy-Topic, Tokens)."""
from __future__ import annotations

import logging
import os
import sys

SECRET_ENV_VARS = (
    "OPENROUTER_API_KEY", "NTFY_TOPIC", "NTFY_TOKEN", "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID", "SMTP_APP_PASSWORD", "DISCORD_WEBHOOK_URL", "SMTP_EMAIL", "YOUTUBE_API_KEY", "HEALTHCHECKS_URL",
)


def _secret_values() -> list[str]:
    vals = [os.environ.get(k, "") for k in SECRET_ENV_VARS]
    return [v for v in vals if v and len(v) >= 6]


def redact(text: str, extra: list[str] | None = None) -> str:
    for v in _secret_values() + list(extra or []):
        if v and v in text:
            text = text.replace(v, "***")
    return text


class SecretFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # pragma: no cover - defensive
            return True
        red = redact(msg)
        if red != msg:
            record.msg, record.args = red, ()
        return True


def setup_logging(level: str | None = None) -> logging.Logger:
    level_name = (level or os.environ.get("LOG_LEVEL") or "INFO").upper()
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S"))
    handler.addFilter(SecretFilter())
    root.addHandler(handler)
    root.setLevel(getattr(logging, level_name, logging.INFO))
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    return logging.getLogger("radar")
