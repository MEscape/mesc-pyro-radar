"""Generischer RSS/Atom-Scraper (Nachrichten-Feeds, Hersteller-Blogs, ...)."""
from __future__ import annotations

from datetime import datetime
from urllib.parse import quote_plus

import feedparser

from app.models import RawItem
from app.scrapers.base import Scraper, ScrapeResult
from app.utils.helpers import canonical_url, clean_text, html_to_text, parse_dt, sha1, youtube_ids


def parse_generic_feed(xml_text: str, source_id: str, max_items: int = 30) -> list[RawItem]:
    feed = feedparser.parse(xml_text)
    out: list[RawItem] = []
    for e in feed.entries[:max_items]:
        link = e.get("link") or ""
        if not link:
            continue
        html = e["content"][0]["value"] if e.get("content") else (e.get("summary") or "")
        ext = e.get("id") or link
        out.append(RawItem(
            source_id=source_id, external_id=sha1(canonical_url(ext))[:20], url=canonical_url(link),
            title=clean_text(e.get("title") or link), text=html_to_text(html, 3000),
            author=e.get("author"), published_at=parse_dt(e.get("published") or e.get("updated")),
            kind="article", youtube_ids=youtube_ids(html),
        ))
    return out


class RssScraper(Scraper):
    def _fetch(self) -> ScrapeResult:
        url = self.source.rss_url or self.source.url
        st = self.db.get_source_state(self.source.id)
        res = self.http.get(url, etag=st["etag"], last_modified=st["last_modified"])
        if res.not_modified:
            return ScrapeResult(status="not_modified")
        if not res.ok:
            return self.from_http_error(res)
        head = res.text[:800].lower()
        if "<rss" not in head and "<feed" not in head and "<rdf" not in head:
            return ScrapeResult(status="error", error="Antwort ist kein RSS/Atom")
        items = parse_generic_feed(res.text, self.source.id, int(self.source.extraction.get("max_items", 30)))
        return ScrapeResult(items=items, etag=res.headers.get("etag"), last_modified=res.headers.get("last-modified"))


def build_search_url(query: str, now: datetime | None = None) -> str:
    """Google-News-Such-RSS mit dynamischem Jahr: {year}/{next_year} werden ersetzt (nie veraltete Suchen)."""
    from app.utils.helpers import BERLIN, utcnow
    year = (now or utcnow()).astimezone(BERLIN).year
    q = query.format(year=year, next_year=year + 1)
    return f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=de&gl=DE&ceid=DE:de"


class SearchRssScraper(RssScraper):
    """Wie RssScraper, die Feed-URL entsteht aus `query`. Hinweis: Treffer-Links sind Google-Weiterleitungen."""

    def _fetch(self) -> ScrapeResult:
        if not self.source.query:
            return ScrapeResult(status="skipped", error="keine query konfiguriert")
        self.source = self.source.model_copy(update={"rss_url": build_search_url(self.source.query)})
        return super()._fetch()
