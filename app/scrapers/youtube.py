"""YouTube-Monitoring über öffentliche RSS-Feeds (kein API-Key, keine Kosten).

Feed: https://www.youtube.com/feeds/videos.xml?channel_id=UC...  (neueste ~15 Videos, inkl. media:statistics views).
Channel-IDs werden nie geraten: entweder in sources.yaml eingetragen, oder aus einem Handle aufgelöst. In beiden
Fällen wird der Kanaltitel aus dem Feed gegen `expected_title` geprüft, damit kein ähnlich benannter Kanal überwacht wird.
"""
from __future__ import annotations

import logging
import xml.etree.ElementTree as ET

from app.models import RawItem
from app.scrapers.base import Scraper, ScrapeResult
from app.scrapers.discovery import resolve_youtube_channel
from app.scrapers.youtube_api import YouTubeApiError, YouTubeQuotaExceeded
from app.utils.helpers import clean_text, parse_dt, safe_xml_root, to_iso, utcnow

log = logging.getLogger("radar.youtube")
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
      "m": "http://search.yahoo.com/mrss/"}
FEED = "https://www.youtube.com/feeds/videos.xml?channel_id={cid}"


def _norm(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum())


def title_matches(expected: str | None, actual: str | None) -> bool:
    if not expected:
        return True
    return bool(actual) and _norm(expected) in _norm(actual)


def parse_youtube_feed(xml_text: str, source_id: str, role: str = "source") -> tuple[str, list[RawItem]]:
    root = safe_xml_root(xml_text)
    channel_title = clean_text(root.findtext("a:title", default="", namespaces=NS))
    items: list[RawItem] = []
    for e in root.findall("a:entry", NS):
        vid = e.findtext("yt:videoId", default="", namespaces=NS)
        if not vid:
            continue
        group = e.find("m:group", NS)
        desc = clean_text(group.findtext("m:description", default="", namespaces=NS)) if group is not None else ""
        stats = group.find("m:community/m:statistics", NS) if group is not None else None
        rating = group.find("m:community/m:starRating", NS) if group is not None else None
        views = int(stats.get("views")) if stats is not None and (stats.get("views") or "").isdigit() else None
        likes = int(rating.get("count")) if rating is not None and (rating.get("count") or "").isdigit() else None
        link = e.find("a:link", NS)
        items.append(RawItem(
            source_id=source_id, external_id=vid,
            url=link.get("href") if link is not None else f"https://www.youtube.com/watch?v={vid}",
            title=clean_text(e.findtext("a:title", default=vid, namespaces=NS)), text=desc[:3000],
            author=clean_text(e.findtext("a:author/a:name", default=channel_title, namespaces=NS)),
            published_at=parse_dt(e.findtext("a:published", namespaces=NS)), view_count=views, kind="video",
            extra={"channel": channel_title, "ratings": likes, "role": role,
                   "updated": e.findtext("a:updated", namespaces=NS)},
        ))
    return channel_title, items


class YouTubeScraper(Scraper):
    api = None          # YouTubeApi (wird von get_scraper gesetzt, wenn YOUTUBE_API_KEY vorhanden)

    def _fetch_api(self) -> ScrapeResult:
        """Offizielle API: Uploads-Playlist + Statistiken. Der Kanaltitel wird weiterhin gegen expected_title geprüft."""
        s = self.source
        cid = (s.channel_id or "").strip()
        if not cid:
            row = self.db.conn.execute("SELECT channel_id FROM resolved_channels WHERE source_id=?", (s.id,)).fetchone()
            cid = row[0] if row else ""
        if not cid and s.handle:
            ch = self.api.channel_by_handle(s.handle)
            if not ch:
                return ScrapeResult(status="error", error=f"Handle '{s.handle}' nicht gefunden")
            cid = ch["id"]
            self.db.conn.execute("INSERT OR REPLACE INTO resolved_channels(source_id,channel_id,title,resolved_at) VALUES(?,?,?,?)",
                                 (s.id, cid, ch["title"], to_iso(utcnow())))
        if not cid:
            return ScrapeResult(status="skipped", error="weder channel_id noch handle konfiguriert (python -m app resolve-channels zeigt Kandidaten)")
        title, vids = self.api.uploads(cid)
        if vids and not title_matches(s.expected_title, title):
            self.db.conn.execute("DELETE FROM resolved_channels WHERE source_id=?", (s.id,))
            return ScrapeResult(status="error", error=f"Kanaltitel '{title}' passt nicht zu erwartet '{s.expected_title}' – übersprungen")
        stats = self.api.video_stats([v["id"] for v in vids])
        items = [RawItem(source_id=s.id, external_id=v["id"], url=f"https://www.youtube.com/watch?v={v['id']}", title=v["title"] or v["id"],
                         text=v["description"], author=v["channel"] or title, published_at=v["published"], kind="video",
                         view_count=(stats.get(v["id"]) or {}).get("views"),
                         extra={"channel": title, "ratings": (stats.get(v["id"]) or {}).get("likes"),
                                "comments": (stats.get(v["id"]) or {}).get("comments"), "role": s.role, "via": "api"}) for v in vids]
        return ScrapeResult(items=items, info={"channel_title": title, "channel_id": cid, "via": "api"})
    def _resolve_channel_id(self) -> tuple[str | None, str | None]:
        s = self.source
        if s.channel_id:
            return s.channel_id.strip(), None
        row = self.db.conn.execute("SELECT channel_id FROM resolved_channels WHERE source_id=?", (s.id,)).fetchone()
        if row:
            return row[0], None
        if s.handle:
            cid, title, err = resolve_youtube_channel(self.http, s.handle)
            if cid:
                self.db.conn.execute(
                    "INSERT OR REPLACE INTO resolved_channels(source_id,channel_id,title,resolved_at) VALUES(?,?,?,?)",
                    (s.id, cid, title, to_iso(utcnow())))
                return cid, None
            return None, f"Handle '{s.handle}' nicht auflösbar: {err}"
        return None, "weder channel_id noch handle konfiguriert"

    def _fetch(self) -> ScrapeResult:
        if self.api is not None and self.api.available():
            try:
                return self._fetch_api()
            except YouTubeQuotaExceeded as exc:
                log.warning("%s: %s – versuche RSS", self.source.id, exc)       # Rückfall auf RSS (falls robots.txt es erlaubt)
            except YouTubeApiError as exc:
                return ScrapeResult(status="error", error=f"YouTube-API: {exc}")
        cid, err = self._resolve_channel_id()
        if not cid:
            return ScrapeResult(status="skipped", error=err)
        res = self.http.get(FEED.format(cid=cid))
        if res.robots_disallowed:
            return ScrapeResult(status="skipped", error="YouTube-RSS per robots.txt gesperrt – YOUTUBE_API_KEY setzen (kostenlos, siehe README)")
        if not res.ok:
            return self.from_http_error(res)
        try:
            channel_title, items = parse_youtube_feed(res.text, self.source.id, self.source.role)
        except (ET.ParseError, ValueError):
            return ScrapeResult(status="error", error="YouTube-Feed nicht parsebar")
        if not title_matches(self.source.expected_title, channel_title):
            # Sicherheitsnetz gegen ähnlich benannte Kanäle
            self.db.conn.execute("DELETE FROM resolved_channels WHERE source_id=?", (self.source.id,))
            return ScrapeResult(status="error", error=(
                f"Kanaltitel '{channel_title}' passt nicht zu erwartet '{self.source.expected_title}' – übersprungen"))
        return ScrapeResult(items=items, info={"channel_title": channel_title, "channel_id": cid})
