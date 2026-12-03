"""Gemeinsame Typen der Benachrichtigungs-Provider + Nachrichtenformat (kurz, handytauglich)."""
from __future__ import annotations

import secrets
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime

from app.models import CATEGORY_LABELS_DE, CONFIDENCE_LABELS_DE
from app.utils.helpers import fmt_berlin, truncate

PRIORITY_BY_BAND = {"BREAKING": 5, "HIGH PRIORITY": 4, "INTERESTING": 3, "LOW": 2, "ARCHIVE": 1}
TAGS_BY_BAND = {"BREAKING": ["rotating_light", "fireworks"], "HIGH PRIORITY": ["fire", "fireworks"],
                "INTERESTING": ["sparkles"], "LOW": ["mag"], "ARCHIVE": ["file_folder"]}


class NotifyError(Exception):
    """Fehler beim Senden. Enthält nie Secrets (Topic/Token/Webhook)."""


@dataclass
class Notification:
    title: str
    message: str
    priority: int = 3
    click_url: str | None = None
    tags: list[str] = field(default_factory=list)
    kind: str = "new"            # new | update | digest | system | test
    level: str = ""
    item_id: str | None = None
    score: int | None = None
    long_message: str | None = None   # voller Text (z. B. Tagesbericht) für E-Mail
    actions: list[tuple[str, str]] = field(default_factory=list)   # zusätzliche Links/Buttons (Label, URL)

    def full_text(self) -> str:
        """Nachricht inkl. Zusatz-Links (für Kanäle ohne Buttons: Telegram, Discord, E-Mail)."""
        if not self.actions:
            return self.message
        return self.message + "\n" + "\n".join(f"{label}: {url}" for label, url in self.actions)


class Notifier(ABC):
    name = "base"
    fallback_only = False        # True: nur senden, wenn kein Push-Provider erfolgreich war

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def send(self, n: Notification) -> None: ...


def generate_topic(prefix: str = "mesc-pyro") -> str:
    """Kryptografisch zufälliges, nicht erratbares ntfy-Topic."""
    return f"{prefix}-{secrets.token_urlsafe(24)}"


def check_topic(topic: str) -> tuple[bool, str]:
    """Prüft, ob ein Topic nicht trivial erratbar ist. Öffentliche ntfy-Topics sind für JEDEN lesbar, der den Namen kennt."""
    if len(topic) < 16:
        return False, "Topic zu kurz/erratbar (mind. 16 Zeichen, besser `python -m app generate-topic`)"
    classes = sum([any(c.islower() for c in topic), any(c.isupper() for c in topic),
                   any(c.isdigit() for c in topic)])
    if classes < 2 or topic.isalpha():
        return False, "Topic wirkt wie ein Wort/Name – bitte zufällig erzeugen (`python -m app generate-topic`)"
    return True, ""


def format_item_message(*, source: str, title: str, categories: list[str], score: int, hype: int,
                        hype_basis: str, status: str, why: str, summary: str, summary_is_ai: bool,
                        opportunity: str, url: str, detected: datetime, update_note: str = "",
                        extra_lines: list[str] | None = None, max_bytes: int = 1500) -> str:
    cats = ", ".join(CATEGORY_LABELS_DE.get(c, c) for c in categories[:3]) or "Sonstiges"
    hb = {"measured_growth": "gemessen", "signals_only": "geschätzt", "channel_baseline": "Kanal-Vergleich"}.get(hype_basis, "")
    lines = [
        f"Quelle: {source}",
        f"Thema: {truncate(title, 140)}",
        f"Kategorie: {cats}",
        f"Relevanz: {score}/100 · Hype {hype}/100{f' ({hb})' if hb else ''} · Status: {CONFIDENCE_LABELS_DE.get(status, status)}",
    ]
    if update_note:
        lines.append(f"Update: {update_note}")
    if why:
        lines.append(f"Warum wichtig: {truncate(why, 220)}")
    if summary:
        lines.append(f"{'KI-Zusammenfassung' if summary_is_ai else 'Kurzfassung (ohne KI)'}: {truncate(summary, 380)}")
    if opportunity:
        lines.append(f"MESC-Chance: {truncate(opportunity, 240)}")
    for ln in (extra_lines or []):
        lines.append(ln)
    lines.append(f"Link: {url}")
    lines.append(f"Erkannt: {fmt_berlin(detected)}")
    from app.utils.helpers import truncate_bytes
    return truncate_bytes("\n".join(lines), max_bytes + (900 if extra_lines else 0))
