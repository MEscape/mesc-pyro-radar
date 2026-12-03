"""Trend-Erkennung: Begriffe (Marken, Händler, Schlüsselwörter, gelernte Wörter), die plötzlich in mehreren neuen Funden auftauchen.

Beispiel: "Funke" taucht in 6 Stunden in 5 neuen Funden aus 3 Quellen auf, im Schnitt der letzten 7 Tage nur in einem pro Fenster -> Trend.
Das ist ein Frühwarnsignal für virale/aktuelle Themen, bevor ein einzelner Fund den Push-Schwellwert erreicht.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from app.database import Database
from app.utils.helpers import to_iso


def _relevant_tokens(kw) -> set[str]:
    out: set[str] = set()
    for group in (kw.brands, kw.retailers, kw.terms, kw.learned):
        for term in group:
            for t in term.lower().replace("-", " ").split():
                if len(t) >= 4 and not t.isdigit():
                    out.add(t)
    return out - kw.stopwords


def detect_emerging(db: Database, now: datetime, cfg: dict, kw) -> list[dict]:
    window_h = float(cfg.get("window_hours", 6))
    min_items = int(cfg.get("min_items", 3))
    min_ratio = float(cfg.get("min_ratio", 3.0))
    relevant = _relevant_tokens(kw)
    since_recent = to_iso(now - timedelta(hours=window_h))
    since_hist = to_iso(now - timedelta(days=7))
    rows = db.conn.execute(
        "SELECT id, title, url, family, topic_key, first_seen_at FROM items WHERE first_seen_at>=? AND notif_status!='baseline' AND topic_key!=''",
        (since_hist,)).fetchall()
    recent: dict[str, list] = {}
    hist: dict[str, int] = {}
    for r in rows:
        toks = {t for t in r["topic_key"].split() if t in relevant}
        is_recent = r["first_seen_at"] >= since_recent
        for t in toks:
            if is_recent:
                recent.setdefault(t, []).append(r)
            else:
                hist[t] = hist.get(t, 0) + 1
    hist_windows = max(1.0, (7 * 24 - window_h) / window_h)
    out = []
    for tok, items in recent.items():
        fams = {i["family"] for i in items}
        if len(items) < min_items or (len(fams) < 2 and len(items) < min_items + 1):
            continue
        baseline = max(hist.get(tok, 0) / hist_windows, 0.5)
        ratio = len(items) / baseline
        if ratio >= min_ratio:
            out.append({"token": tok, "count": len(items), "families": len(fams), "ratio": round(ratio, 1),
                        "titles": [i["title"] for i in items[:3]], "urls": [i["url"] for i in items[:3]]})
    out.sort(key=lambda t: (t["ratio"], t["count"]), reverse=True)
    return out
