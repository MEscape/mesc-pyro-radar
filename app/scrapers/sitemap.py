"""Sitemap-Monitor: neue/aktualisierte URLs (z. B. Neuheiten-Seiten) per <lastmod> finden. Nur XML, kein Seitenabruf."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from app.models import RawItem
from app.scrapers.base import Scraper, ScrapeResult
from app.utils.helpers import canonical_url, parse_dt, safe_xml_root, sha1

_NS = re.compile(r"\{[^}]*\}")


def _tag(el) -> str:
    return _NS.sub("", el.tag)


def parse_sitemap(xml_text: str) -> tuple[str, list[tuple[str, datetime | None]]]:
    """-> ('index'|'urlset', [(loc, lastmod)])"""
    root = safe_xml_root(xml_text)
    kind = "index" if _tag(root) == "sitemapindex" else "urlset"
    out = []
    for node in root:
        loc = lm = None
        for ch in node:
            if _tag(ch) == "loc":
                loc = (ch.text or "").strip()
            elif _tag(ch) == "lastmod":
                lm = parse_dt((ch.text or "").strip())
        if loc:
            out.append((loc, lm))
    return kind, out


class SitemapScraper(Scraper):
    def _fetch(self) -> ScrapeResult:
        s = self.source
        if not s.url:
            return ScrapeResult(status="skipped", error="keine URL konfiguriert")
        include = re.compile(s.include_pattern or s.extraction.get("include_pattern") or
                             r"(neuheit|prospekt|katalog|flyer|feuerwerk|silvester|\.pdf)", re.I)
        max_items = int(s.extraction.get("max_items", 30))
        res = self.http.get(s.url)
        if not res.ok:
            return self.from_http_error(res)
        try:
            kind, entries = parse_sitemap(res.text)
        except (ET.ParseError, ValueError):
            return ScrapeResult(status="error", error="Sitemap nicht parsebar (oder DTD abgelehnt)")
        if kind == "index":     # eine Ebene tiefer, höchstens 3 Teil-Sitemaps (neueste zuerst)
            entries.sort(key=lambda e: e[1] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
            merged: list[tuple[str, datetime | None]] = []
            for loc, _ in entries[: int(s.extraction.get("max_sitemaps", 3))]:
                sub = self.http.get(loc)
                if sub.ok:
                    try:
                        merged += parse_sitemap(sub.text)[1]
                    except (ET.ParseError, ValueError):
                        continue
            entries = merged
        entries = [e for e in entries if include.search(e[0])]
        entries.sort(key=lambda e: e[1] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)   # neueste zuerst, dann kappen
        items = []
        for loc, lm in entries[:max_items]:
            slug = canonical_url(loc).rstrip("/").rsplit("/", 1)[-1].rsplit(".", 1)[0].replace("-", " ").replace("_", " ")
            items.append(RawItem(source_id=s.id, external_id=sha1(canonical_url(loc))[:20], url=canonical_url(loc),
                                 title=slug.title() or loc, published_at=lm, kind="link",
                                 text=f"Sitemap-URL {loc} (zuletzt geändert: {lm.date() if lm else 'unbekannt'})",
                                 extra={"is_pdf": loc.lower().split("?")[0].endswith(".pdf"), "lastmod": lm.isoformat() if lm else None}))
        return ScrapeResult(items=items, info={"urls_matching": len(entries)})
