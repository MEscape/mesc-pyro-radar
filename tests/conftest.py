"""Gemeinsame Test-Hilfen: Fake-HTTP, Fake-Provider, Fake-KI, Konfiguration."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.config import AppConfig, load_config
from app.database import Database
from app.intelligence.ai_analyzer import AIAnalyzer
from app.notifications.base import Notification, Notifier, NotifyError
from app.notifications.manager import NotificationManager
from app.utils.http import HttpResult

FIX = Path(__file__).parent / "fixtures"


def fixture_text(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


class FakeHttp:
    """Ersetzt HttpClient: liefert vorbereitete Antworten je URL; zählt Aufrufe."""

    def __init__(self, routes: dict[str, str | HttpResult] | None = None):
        self.routes = routes or {}
        self.calls: list[str] = []

    def get(self, url, etag=None, last_modified=None, headers=None, max_bytes=None) -> HttpResult:
        self.calls.append(url)
        r = self.routes.get(url)
        if r is None:
            return HttpResult(url=url, status=404, error="HTTP 404")
        if isinstance(r, HttpResult):
            return r
        return HttpResult(url=url, status=200, text=r, content=r.encode())


class FakeProvider(Notifier):
    name = "fake"

    def __init__(self, fail: bool = False):
        self.sent: list[Notification] = []
        self.fail = fail

    def is_configured(self) -> bool:
        return True

    def send(self, n: Notification) -> None:
        if self.fail:
            raise NotifyError("fake failure")
        self.sent.append(n)


class FakeAIClient:
    """Gibt für jeden Fund im Prompt ein gültiges JSON zurück (oder simuliert Fehler)."""

    def __init__(self, relevance=90, status="confirmed", raise_exc=None, garbage=False, key_info=None, brief=False):
        self.relevance, self.status, self.raise_exc, self.garbage, self.brief = relevance, status, raise_exc, garbage, brief
        self._key_info = key_info
        self.calls: list[dict] = []

    def catalog(self):
        return [{"id": "qwen/qwen3-next-80b-a3b-instruct:free", "pricing": {"prompt": "0", "completion": "0"},
                 "supported_parameters": ["response_format"]},
                {"id": "nvidia/nemotron-3-super-120b-a12b:free", "pricing": {"prompt": "0", "completion": "0"}}]

    def key_info(self):
        return self._key_info

    def chat(self, model, system, user, max_tokens=1800):
        self.calls.append({"model": model, "user": user})
        if self.raise_exc:
            raise self.raise_exc
        if self.garbage:
            return "Ich bin kein JSON"
        if "TAGESBERICHT" in system:
            return json.dumps({"fazit": "Heute gab es einen Prospekt. https://evil.de", "ideen": ["Prospekt-Check", "Neuheiten-Überblick"]})
        ids = re.findall(r'<<<ITEM id="([^"]+)"', user)
        return json.dumps({"results": [{
            "id": i, "what_happened": "Etwas passiert.", "what_is_new": "Neu.", "why_relevant": "Relevant für MESC.",
            "relevance": self.relevance, "status": self.status, "urgency": "high", "summary_de": "Testzusammenfassung.",
            "mesc_opportunity": "Überblicksvideo.", "video_titles": ["Testtitel"], "categories": ["PRODUCT_NEWS"],
            "suggested_keywords": ["Fan Box"],
            **({"hook_de": "Der Lidl-Prospekt ist da – das steckt drin https://x.de", "talking_points": ["Batterien von Funke", "Preise ab 9,99 €", "**Fan Box**"],
                "verify_before_publish": ["Gültigkeit prüfen", "Preise gegenprüfen"], "short_idea_de": "3 Highlights in 30 Sekunden",
                "thumbnail_text_de": "LIDL 2026!"} if self.brief and "briefing: ja" in user else {})} for i in ids]})


@pytest.fixture
def cfg() -> AppConfig:
    c = load_config(load_dotenv=False)
    c.settings.http["min_delay_seconds"] = 0
    return c


@pytest.fixture
def db(tmp_path) -> Database:
    d = Database(tmp_path / "t.sqlite")
    yield d
    d.close()


class Clock:
    def __init__(self, start=datetime(2026, 12, 1, 14, 40, tzinfo=timezone.utc)):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)
        return self.t
