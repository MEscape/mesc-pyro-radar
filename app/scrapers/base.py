"""Basisklasse + Ergebnisobjekt für alle Scraper. Scraper werfen nie nach außen (Fehlerisolation)."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app.database import Database
from app.models import RawItem, Source
from app.utils.http import HttpClient, HttpResult

log = logging.getLogger("radar.scraper")


@dataclass
class ScrapeResult:
    items: list[RawItem] = field(default_factory=list)
    status: str = "ok"            # ok | not_modified | skipped | error | blocked
    error: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    page_hash: str | None = None
    info: dict = field(default_factory=dict)


class Scraper:
    """Subklassen implementieren `_fetch`. `fetch` fängt ALLE Ausnahmen ab."""

    def __init__(self, source: Source, http: HttpClient, db: Database, keywords=None):
        self.source, self.http, self.db, self.keywords = source, http, db, keywords

    def fetch(self) -> ScrapeResult:
        try:
            return self._fetch()
        except Exception as exc:  # noqa: BLE001 - Fehlerisolation: eine Quelle darf nie den Lauf stoppen
            log.exception("Quelle %s: unerwarteter Fehler", self.source.id)
            return ScrapeResult(status="error", error=f"{type(exc).__name__}: {exc}"[:300])

    def _fetch(self) -> ScrapeResult:  # pragma: no cover
        raise NotImplementedError

    @staticmethod
    def from_http_error(res: HttpResult) -> ScrapeResult:
        if res.blocked:
            return ScrapeResult(status="blocked", error=res.error)
        if res.robots_disallowed:
            return ScrapeResult(status="skipped", error="robots.txt verbietet Abruf")
        return ScrapeResult(status="error", error=res.error or f"HTTP {res.status}")
