"""Hype-Score 0-100 aus Aktivitäts-SIGNALEN (nicht aus historischen Gesamtwerten).

Prinzipien
* Historische Gesamt-Aufrufe/-Antworten allein erzeugen keinen Hype. Gesamtwerte zählen nur klein und nur,
  wenn aktuell Aktivität gemessen wurde.
* Mit >=2 Snapshots im Zeitfenster wird echtes Wachstum gemessen (basis = measured_growth).
  Ohne Messfenster wird aus Alter und Antwortzahl geschätzt (basis = signals_only) und der Wert gedämpft.
* Maßstab ist die eigene Basislinie (90. Perzentil der gemessenen Antwortgeschwindigkeiten der letzten 14 Tage),
  bis genug Daten vorliegen: Standardwert aus settings.yaml.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.database import Database
from app.utils.helpers import from_iso, to_iso


@dataclass
class HypeResult:
    score: int = 0
    basis: str = "none"          # measured_growth | signals_only | channel_baseline | none
    details: dict = field(default_factory=dict)
    explanation: str = ""


def _sat(ratio: float) -> float:
    """Sättigende Abbildung Verhältnis -> 0..100 (1.0 ≈ 39, 4.0 ≈ 86)."""
    return 100.0 * (1.0 - math.exp(-0.5 * max(0.0, ratio)))


def reply_baseline_p90(db: Database, now: datetime, cfg: dict) -> float:
    """90. Perzentil der gemessenen Antwortgeschwindigkeit (Antworten/Std) über alle Threads der letzten 14 Tage."""
    hype = cfg.get("hype", {})
    default = float(hype.get("default_p90_reply_velocity", 3.0))
    since = to_iso(now - timedelta(days=14))
    rows = db.conn.execute(
        "SELECT item_id, MIN(ts) a, MAX(ts) b, MIN(reply_count) r0, MAX(reply_count) r1, COUNT(*) n "
        "FROM snapshots WHERE ts>=? AND reply_count IS NOT NULL GROUP BY item_id HAVING n>=2", (since,)).fetchall()
    vels = []
    for r in rows:
        dt_h = (from_iso(r["b"]) - from_iso(r["a"])).total_seconds() / 3600
        if dt_h >= 0.5 and r["r1"] > r["r0"]:
            vels.append((r["r1"] - r["r0"]) / dt_h)
    if len(vels) < int(hype.get("min_samples_for_baseline", 20)):
        return default
    vels.sort()
    return max(default * 0.5, vels[int(0.9 * (len(vels) - 1))])


def _window_velocity(snaps, now: datetime, window_h: float, min_window_min: float):
    """-> (replies/h, views/h|None, span_hours) oder None, wenn kein Messfenster."""
    cutoff = now - timedelta(hours=window_h)
    pts = [s for s in snaps if from_iso(s["ts"]) >= cutoff] or []
    older = [s for s in snaps if from_iso(s["ts"]) < cutoff]
    if older:                       # letzter Punkt vor dem Fenster als Anker
        pts = [older[-1]] + pts
    if len(pts) < 2:
        return None
    a, b = pts[0], pts[-1]
    span_h = (from_iso(b["ts"]) - from_iso(a["ts"])).total_seconds() / 3600
    if span_h * 60 < min_window_min or a["reply_count"] is None or b["reply_count"] is None:
        return None
    rv = max(0, b["reply_count"] - a["reply_count"]) / span_h
    vv = None
    if a["view_count"] is not None and b["view_count"] is not None:
        vv = max(0, b["view_count"] - a["view_count"]) / span_h
    return rv, vv, span_h


def compute_thread_hype(db: Database, item, now: datetime, cfg: dict, p90: float, related_families: int = 0,
                        competitor_hit: bool = False, distinct_authors: int | None = None) -> HypeResult:
    h = cfg.get("hype", {})
    snaps = db.snapshots_since(item["id"], now - timedelta(days=3))
    replies = item["reply_count"] or 0
    win = _window_velocity(snaps, now, float(h.get("window_hours", 6)), float(h.get("min_window_minutes", 20)))
    d: dict = {"replies_total": replies, "p90_baseline": round(p90, 2)}
    expl: list[str] = []
    if win:
        rv, vv, span_h = win
        base = _sat(rv / p90)
        if vv is not None:
            base = 0.75 * base + 0.25 * _sat(vv / float(h.get("default_p90_view_velocity", 150)))
            d["views_per_hour"] = round(vv, 1)
        basis = "measured_growth"
        d.update(replies_per_hour=round(rv, 2), window_hours=round(span_h, 2))
        expl.append(f"{rv:.1f} Antworten/Std. gemessen über {span_h:.1f} Std.")
    else:
        first = from_iso(item["first_seen_at"])
        flags = __import__("json").loads(item["flags"] or "{}")
        age_h = max(0.25, (now - first).total_seconds() / 3600)
        gap = flags.get("poll_gap_h")
        if gap:                       # Ein neuer Thread kann nicht älter sein als die Lücke seit dem letzten Abruf -> konservative Altersgrenze
            age_h = max(age_h, float(gap))
        is_new_thread = bool(flags.get("new_thread"))
        rv = replies / age_h if (is_new_thread and age_h <= 24) else 0.0
        base = 0.8 * _sat(rv / p90)
        basis = "signals_only"
        d.update(replies_per_hour_estimated=round(rv, 2))
        if rv:
            expl.append(f"≈{rv:.1f} Antworten/Std. seit Entdeckung (Schätzung, kein Messfenster)")
        else:
            expl.append("kein Messfenster – Hype nur aus Signalen abgeleitet")
    bonus = 0.0
    if distinct_authors and distinct_authors >= 3:
        b = min(10, 2 * (distinct_authors - 2))
        bonus += b
        d["distinct_authors_recent_page"] = distinct_authors
        expl.append(f"{distinct_authors} verschiedene Autoren auf der letzten Seite")
    if related_families:
        b = 8 * min(2, related_families)
        bonus += b
        d["independent_source_families"] = related_families
        expl.append(f"{related_families} weitere unabhängige Quellen-Familie(n) berichten")
    if competitor_hit:
        bonus += 6
        d["competitor_covered"] = True
        expl.append("Konkurrenz hat das Thema bereits aufgegriffen")
    if (win and win[0] * win[2] >= 3) or (basis == "signals_only" and base > 0):   # nur bei aktueller Aktivität
        bonus += min(8, math.log10(replies + 1) * 2.5)
    return HypeResult(score=max(0, min(100, int(round(base + bonus)))), basis=basis, details=d,
                      explanation="; ".join(expl))


def compute_video_hype(db: Database, item, now: datetime, channel_median_views: float | None,
                       related_families: int = 0) -> HypeResult:
    published = from_iso(item["published_at"]) or from_iso(item["first_seen_at"])
    age_h = max(1.0, (now - published).total_seconds() / 3600)
    views = item["view_count"] or 0
    d = {"views": views, "age_hours": round(age_h, 1)}
    if channel_median_views and channel_median_views > 0 and age_h <= 96:
        outlier = views / channel_median_views
        score = min(100.0, 35.0 * math.log2(1 + outlier))
        basis = "channel_baseline"
        expl = f"{outlier:.1f}× der typischen Aufrufe dieses Kanals nach {age_h:.0f} Std."
        d["outlier_ratio"] = round(outlier, 2)
    else:
        score, basis = 0.0, "signals_only"
        expl = "keine Kanal-Basislinie – kein Engagement-Vergleich möglich"
    if related_families:
        score += 8 * min(2, related_families)
        expl += f"; {related_families} weitere Quellen-Familie(n) zum Thema"
    return HypeResult(score=max(0, min(100, int(round(score)))), basis=basis, details=d, explanation=expl)


def channel_median_views(db: Database, source_id: str, exclude_id: str, now: datetime) -> float | None:
    rows = db.conn.execute(
        "SELECT view_count FROM items WHERE source_id=? AND id!=? AND view_count IS NOT NULL AND published_at<=? "
        "ORDER BY published_at DESC LIMIT 15", (source_id, exclude_id, to_iso(now - timedelta(days=4)))).fetchall()
    vals = [r[0] for r in rows if r[0] is not None]
    return statistics.median(vals) if len(vals) >= 3 else None
