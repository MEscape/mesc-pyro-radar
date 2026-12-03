"""XenForo-Forum (feuerwerk-forum.de): RSS-Monitoring + optionale HTML-Anreicherung.

Erkenntnisse aus der Analyse (01.12.2026):
* Software: XenForo 1.x (Footer "© 2010-2018 XenForo Ltd."), jede Rubrik hat /forum/<slug>.<id>/index.rss,
  global: /forum/-/index.rss.
* RSS liefert pro THREAD einen Eintrag: <pubDate> = Zeitpunkt der LETZTEN Aktivität (nicht der Erstellung),
  <content:encoded> = Eröffnungsbeitrag, <dc:creator> = Thread-Ersteller, <slash:comments> = Antwortzahl
  (fehlt bei 0). Aufrufzahlen enthält der Feed NICHT -> optional via HTML (ForumListScraper).
* Thread-IDs steigen mit der Erstellung -> "neuer Thread" = ID größer als alles Bekannte; ein erstmals gesehener
  Thread mit kleiner ID ist ein wiederbelebter alter Thread.
"""
from __future__ import annotations

import html as html_lib
import logging
import math
import re

import feedparser
from bs4 import BeautifulSoup

from app.models import RawItem
from app.scrapers.base import Scraper, ScrapeResult
from app.utils.helpers import (canonical_url, clean_text, forum_thread_id, html_to_text, parse_dt,
                               parse_int_de, youtube_ids)

log = logging.getLogger("radar.forum")


def _raw_video_ids(xml_text: str) -> dict[int, list[str]]:
    """YouTube-IDs je Thread aus dem ROHEN Feed-XML. feedparser entfernt <iframe> beim Bereinigen; ein nur eingebettetes Video
    (kein Textlink) wäre sonst unsichtbar und der Konkurrenz-Check würde es übersehen."""
    out: dict[int, list[str]] = {}
    for block in re.split(r"<item[\s>]", xml_text)[1:]:
        m = re.search(r"<link>\s*([^<\s]+)\s*</link>", block)
        tid = forum_thread_id(m.group(1)) if m else None
        if tid is not None:
            ids = youtube_ids(html_lib.unescape(block))
            if ids:
                out[tid] = ids
    return out


def parse_forum_feed(xml_text: str, source_id: str, max_text: int = 4000) -> list[RawItem]:
    feed = feedparser.parse(xml_text)
    raw_ids = _raw_video_ids(xml_text)
    items: list[RawItem] = []
    for e in feed.entries:
        link = e.get("link") or e.get("id") or ""
        tid = forum_thread_id(link)
        if not link or tid is None:
            continue
        html = e["content"][0]["value"] if e.get("content") else (e.get("summary") or "")
        try:
            replies = int(e.get("slash_comments")) if e.get("slash_comments") is not None else 0
        except (TypeError, ValueError):
            replies = 0
        last_activity = parse_dt(e.get("published"))
        items.append(RawItem(
            source_id=source_id, external_id=str(tid), url=canonical_url(link),
            title=clean_text(e.get("title") or f"Thread {tid}"),
            text=html_to_text(html, max_text), author=(e.get("author_detail") or {}).get("name") or e.get("author"),
            published_at=last_activity, reply_count=replies, kind="thread",
            youtube_ids=list(dict.fromkeys([*youtube_ids(html), *raw_ids.get(tid, [])])),
            extra={"last_activity": last_activity.isoformat() if last_activity else None,
                   "published_is_last_activity": True},
        ))
    return items


class ForumRssScraper(Scraper):
    def _fetch(self) -> ScrapeResult:
        st = self.db.get_source_state(self.source.id)
        res = self.http.get(self.source.url, etag=st["etag"], last_modified=st["last_modified"])
        if res.not_modified:
            return ScrapeResult(status="not_modified")
        if not res.ok:
            return self.from_http_error(res)
        items = parse_forum_feed(res.text, self.source.id)
        if not items and "<rss" not in res.text[:500].lower() and "<feed" not in res.text[:500].lower():
            return ScrapeResult(status="error", error="Antwort ist kein RSS/Atom")
        return ScrapeResult(items=items, etag=res.headers.get("etag"), last_modified=res.headers.get("last-modified"))


# --------------------------------------------------------------------------- HTML (best effort)
_REPLIES = re.compile(r"Antworten:?\s*([\d.,]+)", re.I)
_VIEWS = re.compile(r"Aufrufe:?\s*([\d.,]+)", re.I)


def parse_thread_rows(html: str, base_url: str = "https://www.feuerwerk-forum.de/") -> list[RawItem]:
    """Klassen-agnostisch: sucht Thread-Links und liest 'Antworten:'/'Aufrufe:' im umgebenden Container.
    Funktioniert für die Startseiten-Box 'Aktuelle Themen' und Themenlisten.
    """
    soup = BeautifulSoup(html, "html.parser")
    out: dict[int, RawItem] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        tid = forum_thread_id(href)
        title = clean_text(a.get_text(" "))
        if tid is None or tid in out or len(title) < 3 or "whoreplied" in href or title.lower() in {"neu", "unread"}:
            continue
        container = a
        text = ""
        for _ in range(6):
            container = container.parent
            if container is None:
                break
            text = container.get_text(" ", strip=True)
            if _VIEWS.search(text) and _REPLIES.search(text):
                break
        else:
            continue
        if container is None:
            continue
        mr, mv = _REPLIES.search(text), _VIEWS.search(text)
        if not (mr and mv):
            continue
        full = href if href.startswith("http") else base_url.rstrip("/") + "/" + href.lstrip("/")
        out[tid] = RawItem(source_id="", external_id=str(tid), url=canonical_url(full), title=title,
                           reply_count=parse_int_de(mr.group(1)), view_count=parse_int_de(mv.group(1)),
                           kind="thread", extra={"enrichment_only": True})
    return list(out.values())


class ForumListScraper(Scraper):
    """Liefert nur Zähler (Antworten/Aufrufe) für bereits bekannte Threads; neue Funde kommen aus dem RSS."""

    def _fetch(self) -> ScrapeResult:
        res = self.http.get(self.source.url)
        if not res.ok:
            return self.from_http_error(res)
        rows = parse_thread_rows(res.text, self.source.url)
        for r in rows:
            r.source_id = self.source.id
        if not rows:
            return ScrapeResult(status="error", error="keine Thread-Zeilen erkannt (HTML-Struktur geändert?)")
        return ScrapeResult(items=rows)


# --------------------------------------------------------------------------- Neueste Beiträge (Deep Fetch)
def last_page_url(thread_url: str, reply_count: int, per_page: int = 20) -> str:
    pages = max(1, math.ceil((reply_count + 1) / max(1, per_page)))
    base = canonical_url(thread_url).rstrip("/")
    return base + "/" if pages == 1 else f"{base}/page-{pages}"


def parse_posts(html: str, limit: int = 6, max_chars: int = 500) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    posts = soup.select('li[id^="post-"]') or soup.select("li.message") or soup.select("article.message")
    out = []
    for p in posts:
        author = p.get("data-author") or ""
        body = p.select_one(".messageText") or p.select_one("blockquote") or p.select_one(".message-body")
        if body is None:
            continue
        for q in body.select(".bbCodeBlock, .bbCodeQuote, .quote"):
            q.decompose()
        txt = html_to_text(str(body), max_chars)
        if txt:
            out.append({"author": author.strip(), "text": txt})
    return out[-limit:]


def fetch_latest_posts(http, thread_url: str, reply_count: int, per_page: int = 20) -> list[dict]:
    """Best effort: letzte Seite des Threads laden. Fehler -> leere Liste (Pipeline läuft weiter)."""
    try:
        res = http.get(last_page_url(thread_url, reply_count, per_page))
        return parse_posts(res.text) if res.ok else []
    except Exception:  # noqa: BLE001
        log.warning("Deep-Fetch fehlgeschlagen für %s", thread_url)
        return []
