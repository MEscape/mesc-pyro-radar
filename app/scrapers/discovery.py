"""Quellen-Entdeckung: Feeds auf Webseiten finden, YouTube-Kanal-IDs auflösen und verifizieren."""
from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

_CHANNEL_ID = re.compile(r"UC[0-9A-Za-z_-]{22}")


def discover_feeds(html: str, base_url: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    feeds = []
    for link in soup.find_all("link", rel=lambda v: v and "alternate" in v):
        t = (link.get("type") or "").lower()
        if "rss" in t or "atom" in t:
            feeds.append(urljoin(base_url, link.get("href", "")))
    return feeds


def parse_channel_page(html: str) -> tuple[str | None, str | None]:
    """Liest (channel_id, titel) aus einer YouTube-Kanalseite. Bevorzugt <link rel=canonical>/RSS-Link/externalId."""
    soup = BeautifulSoup(html, "html.parser")
    cid = None
    canon = soup.find("link", rel="canonical")
    if canon and "/channel/" in (canon.get("href") or ""):
        m = _CHANNEL_ID.search(canon["href"])
        cid = m.group(0) if m else None
    if not cid:
        rss = soup.find("link", rel="alternate", type="application/rss+xml")
        if rss and "channel_id=" in (rss.get("href") or ""):
            m = _CHANNEL_ID.search(rss["href"])
            cid = m.group(0) if m else None
    if not cid:
        m = re.search(r'"(?:externalId|channelId|browseId)"\s*:\s*"(UC[0-9A-Za-z_-]{22})"', html)
        cid = m.group(1) if m else None
    og = soup.find("meta", property="og:title")
    title = og.get("content") if og else (soup.title.string.strip() if soup.title and soup.title.string else None)
    return cid, title


def channel_page_url(handle_or_url: str) -> str:
    v = handle_or_url.strip()
    if v.startswith("http"):
        return v
    if v.startswith("UC") and len(v) == 24:
        return f"https://www.youtube.com/channel/{v}"
    return f"https://www.youtube.com/@{v.lstrip('@')}"


def resolve_youtube_channel(http, handle_or_url: str) -> tuple[str | None, str | None, str | None]:
    """-> (channel_id, titel, fehler). Kein Raten: ohne eindeutige Treffer-ID kommt None zurück."""
    v = handle_or_url.strip()
    if v.startswith("UC") and len(v) == 24 and _CHANNEL_ID.fullmatch(v):
        return v, None, None
    res = http.get(channel_page_url(v))
    if not res.ok:
        return None, None, res.error or f"HTTP {res.status}"
    cid, title = parse_channel_page(res.text)
    return (cid, title, None) if cid else (None, title, "keine Channel-ID auf der Seite gefunden")


_YT_LINK = re.compile(r"youtube\.com/(?:channel/(UC[0-9A-Za-z_-]{22})|(@[\w.\-]{3,40}))")


def discover_site(http, url: str) -> dict:
    """Findet auf einer Seite: RSS/Atom-Feeds, Sitemaps (aus robots.txt), YouTube-Kanäle, PDF-Links. Respektiert robots.txt."""
    from urllib.parse import urlsplit
    res = http.get(url)
    out: dict = {"url": url, "ok": res.ok, "error": res.error, "feeds": [], "sitemaps": [], "youtube": [], "pdfs": []}
    if not res.ok:
        return out
    out["feeds"] = list(dict.fromkeys(discover_feeds(res.text, res.url or url)))
    soup = BeautifulSoup(res.text, "html.parser")
    out["pdfs"] = list(dict.fromkeys(urljoin(url, a["href"]) for a in soup.find_all("a", href=True)
                                     if a["href"].lower().split("?")[0].endswith(".pdf")))[:15]
    yt = []
    for m in _YT_LINK.finditer(res.text):
        yt.append(m.group(1) or m.group(2))
    out["youtube"] = list(dict.fromkeys(yt))[:10]
    p = urlsplit(url)
    rb = http.get(f"{p.scheme}://{p.netloc}/robots.txt")
    if rb.ok:
        out["sitemaps"] = [ln.split(":", 1)[1].strip() for ln in rb.text.splitlines() if ln.lower().startswith("sitemap:")][:5]
    return out
