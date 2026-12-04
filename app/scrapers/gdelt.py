"""Nachrichten-Entdeckung über die kostenlose GDELT-DOC-API (offizielle, für Programme gedachte Schnittstelle, kein Key).

Ersatz für die Google-News-Such-RSS, die robots.txt für Programme sperrt. GDELT bittet um höchstens 1 Anfrage pro 5 Sekunden
(-> host_delays in settings.yaml). Syntax: Leerzeichen = UND, ODER in Klammern, z. B. '(Lidl OR Aldi) Feuerwerk Prospekt sourcelang:german'.
Antwort: JSON {"articles":[{url,title,seendate,domain,language,sourcecountry}]}; bei Fehlern kommt Klartext statt JSON.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import quote_plus

from app.models import RawItem
from app.scrapers.base import Scraper, ScrapeResult
from app.utils.helpers import BERLIN, canonical_url, clean_text, sha1, utcnow

BASE = "https://api.gdeltproject.org/api/v2/doc/doc"


def build_gdelt_url(query: str, timespan: str = "1d", maxrecords: int = 25, now: datetime | None = None) -> str:
    year = (now or utcnow()).astimezone(BERLIN).year
    q = query.format(year=year, next_year=year + 1)
    return f"{BASE}?query={quote_plus(q)}&mode=artlist&format=json&sort=datedesc&maxrecords={int(maxrecords)}&timespan={quote_plus(timespan)}"


def _seen(s: str | None) -> datetime | None:
    try:
        return datetime.strptime(s or "", "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_gdelt(text: str, source_id: str, max_items: int = 25) -> list[RawItem]:
    data = json.loads(text)
    out: list[RawItem] = []
    for a in (data.get("articles") or [])[:max_items]:
        url, title = a.get("url") or "", clean_text(a.get("title") or "")
        if not url or not title:
            continue
        dom = a.get("domain") or ""
        out.append(RawItem(source_id=source_id, external_id=sha1(canonical_url(url))[:20], url=canonical_url(url), title=title,
                           text=f"{title} ({dom}, {a.get('language', '')})", published_at=_seen(a.get("seendate")), kind="article",
                           extra={"domain": dom, "language": a.get("language"), "via": "gdelt"}))
    return out


class GdeltScraper(Scraper):
    def _fetch(self) -> ScrapeResult:
        s = self.source
        if not s.query:
            return ScrapeResult(status="skipped", error="keine query konfiguriert")
        url = build_gdelt_url(s.query, str(s.extraction.get("timespan", "1d")), int(s.extraction.get("max_items", 25)))
        res = self.http.get(url)
        if not res.ok:
            return self.from_http_error(res)
        body = res.text.strip()
        if not body:
            return ScrapeResult(items=[])                       # leere Antwort = keine Treffer
        try:
            items = parse_gdelt(body, s.id, int(s.extraction.get("max_items", 25)))
        except (ValueError, AttributeError):
            return ScrapeResult(status="error", error=f"GDELT-Antwort kein JSON: {clean_text(body)[:80]}")
        return ScrapeResult(items=items)
