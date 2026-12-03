"""Kleine, gut testbare Hilfsfunktionen (Zeit, URLs, Text, IDs)."""
from __future__ import annotations

import hashlib
import html as _html
import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import warnings

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from dateutil import parser as _dtparser

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)   # Fremdseiten liefern oft XML als HTML

BERLIN = ZoneInfo("Europe/Berlin")

_TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "srsltid", "fbclid", "gclid", "mc_cid", "mc_eid", "is", "si", "igshid",
}
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_WS = re.compile(r"[ \t\u00a0]+")
_NL = re.compile(r"\n{3,}")
_YT_RE = re.compile(
    r"(?:youtube(?:-nocookie)?\.com/(?:embed/|watch\?(?:[^\s\"'<>]*&)?v=|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)
_FORUM_ID_RE = re.compile(r"(?:^|/)(?:thema|threads?)/[^/?#]*?\.(\d+)(?:/|$|\?|#)")


def in_season(now: datetime, cfg: dict | None) -> bool:
    """Feuerwerks-Saison (Standard 15.10.-05.01., Europe/Berlin)."""
    cfg = cfg or {}
    local = now.astimezone(BERLIN)
    sm, sd = (int(x) for x in str(cfg.get("start", "10-15")).split("-"))
    em, ed = (int(x) for x in str(cfg.get("end", "01-05")).split("-"))
    md = (local.month, local.day)
    return (md >= (sm, sd) or md <= (em, ed)) if (sm, sd) > (em, ed) else ((sm, sd) <= md <= (em, ed))


def safe_xml_root(text: str):
    """XML parsen, aber DTD/Entity-Deklarationen ablehnen (Schutz vor Entity-Expansion/XXE bei fremden Feeds)."""
    import xml.etree.ElementTree as ET
    head = (text or "")[:4000].upper()
    if "<!DOCTYPE" in head or "<!ENTITY" in head:
        raise ValueError("XML mit DOCTYPE/ENTITY abgelehnt")
    return ET.fromstring(text)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def from_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return parse_dt(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = _dtparser.parse(value)
    except (ValueError, OverflowError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_berlin(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BERLIN)


def fmt_berlin(dt: datetime) -> str:
    return to_berlin(dt).strftime("%d.%m.%Y %H:%M:%S (Europe/Berlin)")


def sha1(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()


def canonical_url(url: str) -> str:
    """Normalisiert URLs (Host klein, ohne Fragment/Tracking, Forum-Thread-URLs auf Basis-URL)."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    if not parts.scheme:
        return url.strip()
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k.lower() not in _TRACKING_PARAMS]
    path = parts.path or "/"
    m = re.match(r"^(/(?:thema|threads?)/[^/]*?\.\d+)(?:/.*)?$", path)
    if m:
        path = m.group(1) + "/"
        query = []
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), ""))


def forum_thread_id(url: str) -> int | None:
    m = _FORUM_ID_RE.search(url)
    return int(m.group(1)) if m else None


def youtube_ids(text: str) -> list[str]:
    seen: list[str] = []
    for m in _YT_RE.finditer(text or ""):
        if m.group(1) not in seen:
            seen.append(m.group(1))
    return seen


def clean_text(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", _html.unescape(s))
    s = _CTRL.sub("", s)
    s = "\n".join(_WS.sub(" ", line).strip() for line in s.splitlines())
    return _NL.sub("\n\n", s).strip()


def html_to_text(markup: str | None, max_len: int | None = None) -> str:
    """HTML -> reiner Text. Entfernt Skripte/Styles/Bilder; <br> und Blöcke werden zu Zeilenumbrüchen."""
    if not markup:
        return ""
    soup = BeautifulSoup(markup, "html.parser")
    for tag in soup(["script", "style", "noscript", "iframe", "img", "svg", "form"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.find_all(["p", "div", "li", "tr", "h1", "h2", "h3", "h4"]):
        block.append("\n")
    text = clean_text(soup.get_text())
    return truncate(text, max_len) if max_len else text


def truncate(s: str, n: int, ellipsis: str = "…") -> str:
    if n <= 0:
        return ""
    return s if len(s) <= n else s[: max(0, n - len(ellipsis))].rstrip() + ellipsis


def truncate_bytes(s: str, max_bytes: int) -> str:
    raw = s.encode("utf-8")
    if len(raw) <= max_bytes:
        return s
    return raw[: max_bytes - 3].decode("utf-8", "ignore").rstrip() + "..."


def parse_int_de(s: str | None) -> int | None:
    """'219.512' / '1,2 Mio' -> int (nur einfache Fälle, sonst None)."""
    if not s:
        return None
    s = s.strip().lower().replace("\u00a0", " ")
    m = re.match(r"^([\d.,\s]+)\s*(mio|k|tsd)?\.?$", s)
    if not m:
        return None
    num, unit = m.group(1).strip(), m.group(2)
    try:
        if unit:
            val = float(num.replace(".", "").replace(",", ".")) if "," in num else float(num.replace(" ", ""))
            return int(val * {"mio": 1_000_000, "k": 1000, "tsd": 1000}[unit])
        return int(re.sub(r"[.,\s]", "", num))
    except ValueError:
        return None


def mask(value: str, keep: int = 3) -> str:
    if not value:
        return ""
    return value[:keep] + "…" + f"({len(value)})" if len(value) > keep else "***"
