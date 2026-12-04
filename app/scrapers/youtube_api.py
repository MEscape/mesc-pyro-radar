"""Offizielle YouTube Data API v3 (kostenlos: 10.000 Einheiten/Tag) als Ersatz für den per robots.txt gesperrten RSS-Feed.

Kosten je Abfrage: playlistItems.list = 1, videos.list = 1, channels.list = 1, search.list = 100 (nur beim Kanal-Suchen).
Pro Kanal und Abruf: 2 Einheiten -> 5 Kanäle alle 10 Min. ≈ 1.440 Einheiten/Tag. Ein lokaler Zähler hält das Tagesbudget ein.
Der API-Key steht nur in der Umgebungsvariable YOUTUBE_API_KEY; Fehlermeldungen enthalten nie URL/Key.
"""
from __future__ import annotations

import logging
from datetime import timedelta

import requests

from app.database import Database
from app.utils.helpers import clean_text, parse_dt, to_iso, utcnow

log = logging.getLogger("radar.ytapi")
API = "https://www.googleapis.com/youtube/v3"


class YouTubeApiError(Exception):
    """Fehler ohne Secrets (kein Key, keine URL)."""


class YouTubeQuotaExceeded(YouTubeApiError):
    pass


class YouTubeApi:
    def __init__(self, key: str, db: Database, session: requests.Session | None = None, daily_units: int = 8000):
        self.key, self.db, self.session, self.daily_units = key, db, session or requests.Session(), daily_units

    # -- Quota ------------------------------------------------------------------------
    @staticmethod
    def _today() -> str:
        return utcnow().strftime("%Y-%m-%d")

    def units_today(self) -> int:
        return int(self.db.kv_get(f"yt_units:{self._today()}", "0") or 0)

    def available(self) -> bool:
        until = self.db.kv_get("yt_disabled_until")
        if until and utcnow().isoformat() < until:
            return False
        return bool(self.key) and self.units_today() < self.daily_units

    def _get(self, path: str, params: dict, cost: int) -> dict:
        if self.units_today() + cost > self.daily_units:
            raise YouTubeQuotaExceeded("Tagesbudget für YouTube-API-Einheiten ausgeschöpft")
        try:
            r = self.session.get(f"{API}/{path}", params={**params, "key": self.key}, timeout=15)
        except requests.RequestException as exc:
            raise YouTubeApiError(f"Netzwerkfehler ({type(exc).__name__})") from None
        self.db.kv_incr(f"yt_units:{self._today()}", cost)
        if r.status_code == 200:
            try:
                return r.json()
            except ValueError:
                raise YouTubeApiError("Antwort kein JSON") from None
        reason = ""
        try:
            reason = (r.json().get("error", {}).get("errors") or [{}])[0].get("reason", "")
        except (ValueError, AttributeError, IndexError):
            pass
        if r.status_code == 403 and reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"):
            nxt = (utcnow() + timedelta(days=1)).replace(hour=8, minute=5, second=0, microsecond=0)     # Reset 00:00 PT ≈ 08:00 UTC
            self.db.kv_set("yt_disabled_until", to_iso(nxt) or "")
            raise YouTubeQuotaExceeded("Tageskontingent der YouTube-API erreicht")
        if r.status_code in (400, 401, 403):
            raise YouTubeApiError(f"API-Key ungültig oder 'YouTube Data API v3' nicht aktiviert/eingeschränkt (HTTP {r.status_code}, {reason or 'ohne Grund'})")
        if r.status_code == 404:
            raise YouTubeApiError("nicht gefunden (404)")
        raise YouTubeApiError(f"HTTP {r.status_code}")

    # -- Kanäle ----------------------------------------------------------------------
    @staticmethod
    def _chan(it: dict) -> dict:
        sn, st = it.get("snippet", {}), it.get("statistics", {})
        return {"id": it.get("id"), "title": clean_text(sn.get("title", "")), "handle": sn.get("customUrl", ""),
                "subscribers": int(st["subscriberCount"]) if str(st.get("subscriberCount", "")).isdigit() else None,
                "videos": int(st["videoCount"]) if str(st.get("videoCount", "")).isdigit() else None}

    def channel_by_handle(self, handle: str) -> dict | None:
        d = self._get("channels", {"part": "snippet,statistics", "forHandle": "@" + handle.lstrip("@")}, 1)
        items = d.get("items") or []
        return self._chan(items[0]) if items else None

    def channel_by_id(self, cid: str) -> dict | None:
        d = self._get("channels", {"part": "snippet,statistics", "id": cid}, 1)
        items = d.get("items") or []
        return self._chan(items[0]) if items else None

    def search_channels(self, query: str, n: int = 5) -> list[dict]:
        """Kanalsuche (100 Einheiten!) – nur für `resolve-channels`. Liefert Kandidaten MIT Statistik zur Auswahl durch den Menschen."""
        d = self._get("search", {"part": "snippet", "type": "channel", "q": query, "maxResults": n}, 100)
        ids = [it["id"]["channelId"] for it in d.get("items", []) if it.get("id", {}).get("channelId")]
        if not ids:
            return []
        full = self._get("channels", {"part": "snippet,statistics", "id": ",".join(ids)}, 1)
        return [self._chan(it) for it in full.get("items", [])]

    # -- Uploads ---------------------------------------------------------------------
    def uploads(self, channel_id: str, n: int = 15) -> tuple[str, list[dict]]:
        """Neueste Uploads eines Kanals über die Uploads-Playlist ('UU' + Kanal-ID ohne 'UC')."""
        if not channel_id.startswith("UC") or len(channel_id) != 24:
            raise YouTubeApiError("ungültige Kanal-ID")
        d = self._get("playlistItems", {"part": "snippet,contentDetails", "playlistId": "UU" + channel_id[2:], "maxResults": n}, 1)
        items, title = [], ""
        for it in d.get("items", []):
            sn, cd = it.get("snippet", {}), it.get("contentDetails", {})
            vid = cd.get("videoId") or sn.get("resourceId", {}).get("videoId")
            if not vid or sn.get("title") in ("Private video", "Deleted video"):
                continue
            title = title or sn.get("videoOwnerChannelTitle") or sn.get("channelTitle") or ""
            items.append({"id": vid, "title": clean_text(sn.get("title", "")), "description": clean_text(sn.get("description", ""))[:3000],
                          "published": parse_dt(cd.get("videoPublishedAt") or sn.get("publishedAt")), "channel": clean_text(title)})
        return clean_text(title), items

    def video_stats(self, ids: list[str]) -> dict[str, dict]:
        if not ids:
            return {}
        d = self._get("videos", {"part": "statistics", "id": ",".join(ids[:50])}, 1)
        out = {}
        for it in d.get("items", []):
            st = it.get("statistics", {})
            num = lambda k: int(st[k]) if str(st.get(k, "")).isdigit() else None   # noqa: E731
            out[it["id"]] = {"views": num("viewCount"), "likes": num("likeCount"), "comments": num("commentCount")}
        return out
