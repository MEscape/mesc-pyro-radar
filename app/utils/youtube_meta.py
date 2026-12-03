"""Titel/Kanal zu einer YouTube-Video-ID über den öffentlichen oEmbed-Endpunkt (kein API-Key). Best effort, gecacht.

Zweck: Ist in einem Forum-Thread ein Video verlinkt, wissen wir, WER es veröffentlicht hat -> Konkurrenz-Check.
robots.txt wird vom HttpClient geprüft; verbietet YouTube den Abruf, liefert die Funktion einfach None.
"""
from __future__ import annotations

import json
import logging
from urllib.parse import quote

log = logging.getLogger("radar.ytmeta")


def oembed_lookup(http, db, video_id: str) -> dict | None:
    key = f"ytmeta:{video_id}"
    cached = db.kv_get(key)
    if cached:
        try:
            return json.loads(cached) or None
        except ValueError:
            pass
    url = f"https://www.youtube.com/oembed?url={quote('https://www.youtube.com/watch?v=' + video_id, safe='')}&format=json"
    try:
        res = http.get(url)
        if not res.ok:
            db.kv_set(key, "{}")                       # negativ cachen: nicht bei jedem Zyklus erneut versuchen
            return None
        data = json.loads(res.text)
        meta = {"title": str(data.get("title", ""))[:200], "author": str(data.get("author_name", ""))[:100], "id": video_id}
        db.kv_set(key, json.dumps(meta, ensure_ascii=False))
        return meta
    except Exception:  # noqa: BLE001
        log.info("oEmbed für %s nicht verfügbar", video_id)
        return None
