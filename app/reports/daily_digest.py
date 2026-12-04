"""Tagesbericht (deutsch). Enthält ausschließlich gespeicherte Funde – nichts wird erfunden.
Ist nichts Wichtiges passiert, sagt der Bericht das ausdrücklich."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path

from app.config import AppConfig
from app.database import Database
from app.models import CONFIDENCE_LABELS_DE
from app.notifications.base import Notification
from app.notifications.manager import NotificationManager
from app.utils.helpers import fmt_berlin, from_iso, to_berlin, to_iso, truncate, truncate_bytes

log = logging.getLogger("radar.digest")
REPORT_DIR = Path(__file__).resolve().parent.parent.parent / "reports"


def _cats(row) -> list[str]:
    return json.loads(row["categories"] or "[]")


def _entry(row, n: int | None = None) -> str:
    an = json.loads(row["analysis"] or "{}")
    head = f"### {n}. {row['title']}" if n else f"- **{truncate(row['title'], 110)}**"
    conf = CONFIDENCE_LABELS_DE.get(row["confidence"], row["confidence"])
    lines = [head, f"Quelle: {row['source_name']}  ·  Relevanz: {row['priority_score']}/100  ·  Hype: {row['hype_score']}/100"
             f" ({'gemessen' if row['hype_basis'] == 'measured_growth' else 'geschätzt/Signale'})  ·  Status: {conf}"]
    if row["ai_summary"]:
        lines.append(f"Zusammenfassung (KI): {row['ai_summary']}")
    else:
        lines.append(f"Kurzfassung (ohne KI-Analyse): {truncate(row['text'] or row['title'], 240)}")
    if an.get("why"):
        lines.append(f"Warum wichtig: {an['why']}")
    if row["opportunity"]:
        lines.append(f"MESC-Videochance: {row['opportunity']}")
    lines.append(f"Original: {row['url']}")
    return "\n".join(lines) + "\n"


def build_digest(db: Database, cfg: AppConfig, now: datetime, hours: int = 24, health: dict | None = None,
                 since_dt: datetime | None = None, ai=None) -> tuple[str, dict]:
    since = to_iso(since_dt or (now - timedelta(hours=hours)))
    rows = db.conn.execute(
        "SELECT * FROM items WHERE (first_seen_at>=? OR last_updated_at>=?) AND notif_status!='baseline' "
        "AND notif_status!='suppressed' OR (notif_status='suppressed' AND priority_score>=55 AND first_seen_at>=?) "
        "ORDER BY priority_score DESC", (since, since, since)).fetchall()
    thr = cfg.settings.scoring
    interesting = int(thr.get("interesting", 55))
    top = [r for r in rows if r["priority_score"] >= interesting][:5]
    date_s = to_berlin(now).strftime("%d.%m.%Y")
    span = f"seit {fmt_berlin(since_dt)}" if since_dt else f"letzte {hours} Stunden"
    out = ["# MESC DAILY PYRO INTELLIGENCE", f"*{date_s} · Zeitraum: {span} · erstellt {fmt_berlin(now)}*", ""]
    out.append("## Top 5 Entwicklungen")
    if top:
        for i, r in enumerate(top, 1):
            out.append(_entry(r, i))
    else:
        out.append("Keine wichtigen Entwicklungen in diesem Zeitraum (kein Fund erreichte die Schwelle für 'interessant').\n")
    if ai is not None and top:
        summ = ai.digest_summary([{"title": r["title"], "summary": r["ai_summary"] or truncate(r["text"] or "", 200), "score": r["priority_score"]} for r in top])
        if summ:
            out.append("## KI-Einordnung (nur aus den obigen Funden abgeleitet)")
            out.append(summ["fazit"] + "\n")
            if summ["ideen"]:
                out.append("Ideen der KI: " + " · ".join(summ["ideen"]) + "\n")

    def section(title: str, cats: set[str], min_score: int = 30, limit: int = 8, empty: str = "Nichts Neues.") -> None:
        sel = [r for r in rows if cats & set(_cats(r)) and r["priority_score"] >= min_score][:limit]
        out.append(f"## {title}")
        out.extend(_entry(r) for r in sel) if sel else out.append(empty + "\n")

    chances = sorted([r for r in rows if (r["video_score"] or 0) >= 60], key=lambda r: r["video_score"], reverse=True)[:5]
    out.append("## Videochancen (nach Video-Score)")
    if chances:
        for r in chances:
            an = json.loads(r["analysis"] or "{}")
            vo, br = an.get("opportunity") or {}, an.get("brief") or {}
            out.append(f"- **{truncate(r['title'], 100)}** – Video-Chance {r['video_score']}/100")
            out.append(f"  Zeitfenster: {vo.get('window', '-')} · {vo.get('coverage_label', '')}")
            if br.get("hook"):
                out.append(f"  Hook: {br['hook']}")
            if br.get("talking_points"):
                out.append("  Punkte: " + " · ".join(br["talking_points"][:4]))
            if br.get("verify"):
                out.append("  Vor Veröffentlichung prüfen: " + " · ".join(br["verify"][:3]))
            out.append(f"  Original: {r['url']}")
        out.append("")
    else:
        out.append("Keine Themen mit Video-Score ≥ 60 in diesem Zeitraum.\n")
    section("Neue Produkte", {"NEW_FIREWORKS_RELEASE", "PRODUCT_NEWS"})
    section("Neue Prospekte & Kataloge", {"BROCHURE_OR_PROSPECTUS"})
    section("Hersteller-Ankündigungen", {"MANUFACTURER_ANNOUNCEMENT"})
    section("Konkurrenz-Aktivität", {"COMPETITOR_CONTENT"}, min_score=0, empty="Keine neuen Videos überwachter Konkurrenz-Kanäle (oder Kanäle noch nicht konfiguriert).")
    trending = [r for r in rows if r["hype_score"] >= 50][:6]
    out.append("## Trendende Diskussionen")
    out.extend(_entry(r) for r in trending) if trending else out.append("Keine auffälligen Diskussionsspitzen gemessen.\n")
    kws = db.active_keywords(8)
    out.append("## Aufkommende Themen")
    out.append(("Häufig auftauchende neue Begriffe: " + ", ".join(kws) + "\n") if kws else "Noch keine ausreichende Datenbasis für neue Begriffe.\n")
    out.append("## Empfohlene Videoideen")
    ideas = []
    for r in rows:
        if r["priority_score"] >= interesting:
            for t in json.loads(r["video_titles"] or "[]")[:2]:
                ideas.append(f"- {t}  *(zu: {truncate(r['title'], 60)})*")
    out.append("\n".join(ideas[:8]) + "\n" if ideas else "Keine konkreten Ideen – nichts Relevantes entdeckt.\n")
    unanalyzed = [r for r in rows if r["priority_score"] >= interesting and not r["ai_summary"]][:6]
    out.append("## Nicht vollständig analysiert / evtl. verpasst")
    if unanalyzed:
        out.append("Diese Funde wurden nur regelbasiert bewertet (KI-Limit/Ausfall) – bitte selbst prüfen:")
        out.extend(f"- {truncate(r['title'], 90)} → {r['url']}" for r in unanalyzed)
        out.append("")
    else:
        out.append("Alle relevanten Funde wurden analysiert.\n")
    h = dict(health or {})
    chronic = db.conn.execute(
        "SELECT source_id, last_error, last_success_at FROM source_state WHERE consecutive_failures>=3 ORDER BY source_id").fetchall()
    if chronic:
        h["failed"] = [f"{r['source_id']} ({truncate(r['last_error'] or '?', 40)}{'' if r['last_success_at'] else ', lief noch nie'})" for r in chronic]
    out.append("## Systemstatus")
    out.append(f"- Funde im Zeitraum: {len(rows)}")
    lat = db.conn.execute(
        "SELECT i.first_seen_at fs, i.published_at pa FROM items i WHERE i.kind='thread' AND i.first_seen_at>=? AND i.published_at IS NOT NULL "
        "AND i.flags LIKE '%\"new_thread\": true%' AND (SELECT reply_count FROM snapshots s WHERE s.item_id=i.id ORDER BY s.ts ASC LIMIT 1)=0", (since,)).fetchall()
    mins = sorted(max(0.0, (from_iso(r["fs"]) - from_iso(r["pa"])).total_seconds() / 60) for r in lat)
    if mins:
        out.append(f"- Erkennungsverzögerung neuer Threads (Veröffentlichung → Fund): Median {mins[len(mins) // 2]:.0f} Min., "
                   f"max. {mins[-1]:.0f} Min. (n={len(mins)})")
    if h.get("failed"):
        out.append("- Gestörte Quellen: " + "; ".join(h["failed"][:6]))
    if h.get("needs_config"):
        out.append("- Quellen ohne Konfiguration (übersprungen): " + "; ".join(h["needs_config"][:6]))
    rs = db.run_stats(now - timedelta(hours=24))
    if rs["runs"]:
        trig = ", ".join(f"{k} {v}" for k, v in sorted(rs["triggers"].items()))
        out.append(f"- Läufe in 24 h: {rs['runs']} ({trig}); größte Lücke zwischen zwei Läufen: {rs['max_gap_min']:.0f} Min."
                   + (" ⚠ GitHub-Zeitplan unzuverlässig – README: 'Wiederanlauf-Workarounds'" if rs["max_gap_min"] >= int((cfg.settings.watchdog or {}).get("gap_minutes", 45)) else ""))
    ai_today = int(db.kv_get(f"ai_calls:{now.strftime('%Y-%m-%d')}", "0") or 0)
    budget = ai.daily_budget() if ai is not None else cfg.settings.ai.get("daily_budget", cfg.settings.ai.get("daily_budget_free_tier", 40))
    out.append(f"- KI-Anfragen heute (UTC): {ai_today} / {budget}")
    return "\n".join(out), {"top": len(top), "total": len(rows)}


def compact_for_push(db: Database, cfg: AppConfig, now: datetime, hours: int = 24, since_dt: datetime | None = None) -> str:
    since = to_iso(since_dt or (now - timedelta(hours=hours)))
    rows = db.conn.execute(
        "SELECT * FROM items WHERE first_seen_at>=? AND notif_status!='baseline' AND priority_score>=? "
        "ORDER BY priority_score DESC LIMIT 5", (since, int(cfg.settings.scoring.get("interesting", 55)))).fetchall()
    if not rows:
        return "Keine wichtigen Entwicklungen in den letzten 24 Stunden."
    return truncate_bytes("\n".join(f"{i}. [{r['priority_score']}] {truncate(r['title'], 80)}\n   {r['url']}" for i, r in enumerate(rows, 1)), 3500)


def write_report(text: str, now: datetime) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    p = REPORT_DIR / f"digest-{to_berlin(now).strftime('%Y-%m-%d')}.md"
    p.write_text(text, encoding="utf-8")
    return p


def _due_slot(cfg: AppConfig, local: datetime, db: Database) -> str | None:
    """Berichtszeiten (digest.hours_local, z. B. [8, 20]): jüngster erreichter Zeitpunkt, der heute noch nicht gesendet wurde."""
    slots = sorted(int(h) for h in (cfg.settings.digest.get("hours_local") or [cfg.settings.digest.get("hour_local", 8)]))
    reached = [h for h in slots if h <= local.hour]
    if not reached:
        return None
    key = f"digest_sent:{local.strftime('%Y-%m-%d')}:{reached[-1]}"
    return None if db.kv_get(key) else key


def maybe_send_digest(db: Database, cfg: AppConfig, notifier: NotificationManager, now: datetime,
                      force: bool = False, send: bool = True, health: dict | None = None, ai=None) -> Path | None:
    local = to_berlin(now)
    key = _due_slot(cfg, local, db)
    if not force and key is None:
        return None
    key = key or f"digest_sent:{local.strftime('%Y-%m-%d')}:forced"
    hours = int(cfg.settings.digest.get("hours_back", 24))
    last = from_iso(db.kv_get("digest_last_ts"))
    since_dt = last if last and (now - last) < timedelta(hours=hours) else None      # kein Wiederholen schon gemeldeter Funde
    text, meta = build_digest(db, cfg, now, hours, health, since_dt=since_dt, ai=ai)
    path = write_report(text, now)
    if send and (notifier.providers or notifier.dry_run):
        n = Notification(title=f"MESC Bericht {local.strftime('%d.%m. %H:%M')}: {meta['top']} wichtige Funde",
                         message=compact_for_push(db, cfg, now, hours, since_dt), priority=2, kind="digest", tags=["newspaper"],
                         long_message=text)
        if notifier.send(n):
            db.record_notification(None, "digest", "digest", notifier.names, None, None, now)
    db.kv_set(key, to_iso(now) or "")
    db.kv_set("digest_last_ts", to_iso(now) or "")
    return path
