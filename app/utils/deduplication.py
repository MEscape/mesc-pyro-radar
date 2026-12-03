"""Duplikat- und Themen-Erkennung (stabile IDs, Inhalts-Hash, Cross-Source-Verwandtschaft)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from app.database import Database
from app.utils.helpers import sha1, sha256

_TOKEN = re.compile(r"[a-zäöüß0-9][a-zäöüß0-9\-]{2,}", re.I)
_YEAR_NOISE = re.compile(r"^(20\d\d|\d{1,2}|f[123]|kat)$", re.I)


def item_id(family: str, external_id: str) -> str:
    """Stabile Content-ID: gleiche Familie + externe ID = gleicher Fund, egal über welchen Feed er kam."""
    return sha1(f"{family}:{external_id}")[:24]


def content_hash(title: str, text: str) -> str:
    norm = re.sub(r"\s+", " ", f"{title}\n{text[:2000]}").strip().lower()
    return sha256(norm)


def topic_tokens(title: str, stopwords: set[str]) -> set[str]:
    toks = {t.lower() for t in _TOKEN.findall(title)}
    return {t for t in toks if t not in stopwords and not _YEAR_NOISE.match(t)}


def topic_key(tokens: set[str]) -> str:
    return " ".join(sorted(tokens))


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def find_related(db: Database, own_id: str, own_family: str, tokens: set[str], now: datetime,
                 hours: int = 72) -> dict:
    """Findet inhaltlich verwandte Funde anderer Quellen-Familien (Cross-Source-Signal)."""
    families: set[str] = set()
    related: list[str] = []
    video_ids: list[str] = []
    competitor_ids: list[str] = []
    competitor_hit = False
    for r in db.recent_items(now - timedelta(hours=hours), exclude_id=own_id, limit=600):
        if r["family"] == own_family or not r["topic_key"]:
            continue
        other = set(r["topic_key"].split())
        shared = tokens & other
        if len(shared) >= 2 and jaccard(tokens, other) >= 0.3:
            families.add(r["family"])
            related.append(r["id"])
            if r["kind"] == "video":
                video_ids.append(r["id"])
            if "COMPETITOR_CONTENT" in (r["categories"] or ""):
                competitor_hit = True
                competitor_ids.append(r["id"])
    return {"families": families, "ids": related[:10], "competitor_hit": competitor_hit,
            "video_ids": video_ids[:5], "competitor_ids": competitor_ids[:5]}
