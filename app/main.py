"""Kommandozeile: python -m app <befehl>

  run               ein Überwachungszyklus (Standard; wird von GitHub Actions aufgerufen)
  test-notify       Testbenachrichtigung an alle konfigurierten Provider
  generate-topic    erzeugt ein sicheres, zufälliges ntfy-Topic
  digest            Tagesbericht erzeugen (--send zum Versenden)
  check-sources     prüft alle Quellen live (robots.txt, Erreichbarkeit, Parsing)
  resolve-channels  YouTube-Handles -> Channel-IDs auflösen und Kanalnamen anzeigen
  ai-models         zeigt die gewählten kostenlosen KI-Modelle
  ai-selftest       testet Modelle praktisch (verbraucht Tagesbudget!)
  status            Datenbank-/Quellenstatus
  discover --url U  Feeds/Sitemaps/YouTube/PDF-Links einer Seite finden (neue Quellen hinzufügen)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from app.config import AppConfig, load_config
from app.database import Database
from app.intelligence.ai_analyzer import AIAnalyzer, OpenRouterClient, selftest
from app.notifications.base import Notification, check_topic, generate_topic
from app.notifications.manager import NotificationManager, build_providers
from app.runner import loop_minutes, run_cycles
from app.reports.daily_digest import build_digest, maybe_send_digest, write_report
from app.scrapers import get_scraper
from app.scrapers.discovery import resolve_youtube_channel
from app.scrapers.youtube import title_matches
from datetime import timedelta

from app.notifications.base import Notification as _N
from app.utils.health import ping as health_ping
from app.utils.helpers import fmt_berlin, from_iso, to_iso, utcnow
from app.utils.http import HttpClient
from app.utils.logging import setup_logging


def make_http(cfg: AppConfig) -> HttpClient:
    h = cfg.settings.http
    return HttpClient(user_agent=h.get("user_agent", "MESC-Pyro-Radar/1.0"), connect_timeout=h.get("connect_timeout", 8),
                      read_timeout=h.get("read_timeout", 20), max_bytes=h.get("max_bytes", 3_000_000),
                      min_delay=h.get("min_delay_seconds", 2.0), max_per_host=h.get("max_requests_per_host_per_run", 40),
                      retries=h.get("retries", 2), host_delays=h.get("host_delays"))


def make_ai(cfg: AppConfig, db: Database) -> AIAnalyzer:
    client = OpenRouterClient(cfg.env.openrouter_api_key, timeout=cfg.settings.ai.get("timeout_seconds", 60),
                              max_attempts=cfg.settings.ai.get("max_attempts", 3)) if cfg.env.openrouter_api_key else None
    return AIAnalyzer(db, cfg.settings.ai, client, cfg.env.openrouter_model, cfg.env.openrouter_fallback_model)


def cmd_run(cfg: AppConfig, args) -> int:
    log = setup_logging()
    db = Database(cfg.env.db_path)
    try:
        notifier = NotificationManager(build_providers(cfg.env), dry_run=cfg.env.dry_run or args.dry_run)
        if not notifier.providers and not notifier.dry_run:
            log.warning("Keine Benachrichtigungs-Provider konfiguriert (NTFY_TOPIC fehlt?) – es wird nur gesammelt.")
        elif notifier.names:
            log.info("Aktive Provider: %s", ", ".join(notifier.names))
        ai = make_ai(cfg, db)
        http = make_http(cfg)
        run_started = utcnow()
        trigger = os.environ.get("GITHUB_EVENT_NAME", "lokal")
        prev_start = db.last_run_start()
        gap_min = (run_started - prev_start).total_seconds() / 60 if prev_start else None
        if gap_min is not None:
            log.info("Trigger: %s · Abstand zum vorherigen Lauf: %.0f Min.", trigger, gap_min)
        _watchdog(cfg, db, notifier, gap_min, run_started)
        minutes = loop_minutes(cfg, os.environ.get("LOOP_MINUTES"))
        if minutes:
            log.info("Turbo-Modus: schnelle Abfragen alle %ss für ~%d Min.", (cfg.settings.loop or {}).get("fast_interval_seconds", 120), minutes)
        digest_paths: list = []
        if not db.kv_get("first_run_ts"):
            db.kv_set("first_run_ts", utcnow().isoformat())

        def after_cycle(st, n):          # Berichte prüfen (billig: ein DB-Lookup); in den ersten 3 Stunden nach Systemstart keine (leeren) Berichte
            first = from_iso(db.kv_get("first_run_ts"))
            if first and utcnow() - first < timedelta(hours=3):
                return
            p = maybe_send_digest(db, cfg, notifier, utcnow(), health={"failed": st.failed, "needs_config": st.needs_config}, ai=ai)
            if p:
                digest_paths.append(p)

        stats, cycles = run_cycles(cfg, db, http, notifier, ai, minutes=minutes, after_cycle=after_cycle)
        now = utcnow()
        digest_path = digest_paths[-1] if digest_paths else None
        db.record_run(run_started, trigger, cycles, stats.polled, stats.new_items, stats.notified)
        if cfg.env.healthchecks_url:
            log.info("Healthcheck-Ping: %s", "ok" if health_ping(cfg.env.healthchecks_url) else "fehlgeschlagen")
        week_key = now.strftime("%G-W%V")
        if db.kv_get("last_prune") != week_key:
            db.prune(cfg.settings.retention_days)
            db.kv_set("last_prune", week_key)
        log.info("Lauf fertig (%d Zyklen): %d Quellen abgefragt (%d nicht fällig), neu=%d, Updates=%d, Baseline=%d, bewertet=%d, "
                 "Benachrichtigungen=%d, Fehler=%d", cycles, stats.polled, stats.skipped_not_due, stats.new_items, stats.updated_items,
                 stats.baseline_items, stats.scored, stats.notified, len(stats.failed))
        for f in stats.failed:
            log.warning("Quelle gestört: %s", f)
        for f in stats.needs_config:
            log.info("Quelle braucht Konfiguration: %s", f)
        for n in stats.notes:
            log.warning(n)
        if digest_path:
            log.info("Tagesbericht: %s", digest_path)
        _write_step_summary(stats, notifier, digest_path, trigger, gap_min)
        return 0
    finally:
        db.close()


def _watchdog(cfg: AppConfig, db: Database, notifier, gap_min: float | None, now) -> None:
    """Meldet Lücken zwischen Läufen (GitHub-Zeitplan feuert nicht zuverlässig) – höchstens 1x pro Cooldown."""
    wd = cfg.settings.watchdog or {}
    if gap_min is None or gap_min < float(wd.get("gap_minutes", 45)) or not (notifier.providers or notifier.dry_run):
        return
    last = from_iso(db.kv_get("watchdog_alert"))
    if last and (now - last).total_seconds() < float(wd.get("cooldown_hours", 6)) * 3600:
        return
    ok = notifier.send(_N(title=f"Betriebs-Hinweis: {gap_min:.0f} Min. ohne Lauf", priority=2, kind="system", tags=["warning"],
                          message=(f"Zwischen den letzten beiden Läufen lagen {gap_min:.0f} Minuten (erwartet ≈ 10). Der GitHub-Zeitplan feuert "
                                   "nicht zuverlässig – in der Zwischenzeit könnten Funde verspätet gemeldet worden sein.\n"
                                   "Abhilfe (README → 'Wiederanlauf-Workarounds'): Variable RADAR_SELF_CHAIN=on und/oder externer Auslöser (cron-job.org).")))
    if ok:
        db.kv_set("watchdog_alert", to_iso(now) or "")


def _write_step_summary(stats, notifier, digest_path, trigger: str = "", gap_min: float | None = None) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = ["## MESC Pyro Radar – Laufzusammenfassung", "",
             f"- Quellen abgefragt: **{stats.polled}** (nicht fällig: {stats.skipped_not_due})",
             f"- Neu: **{stats.new_items}**, Updates: {stats.updated_items}, Baseline (still): {stats.baseline_items}",
             f"- Benachrichtigungen gesendet: **{stats.notified}** (fehlgeschlagen: {stats.notify_failed}); Provider: {', '.join(notifier.names) or 'keine'}",
             f"- KI: {json.dumps(stats.ai, ensure_ascii=False)}",
             f"- Trigger: `{trigger}`" + (f" · Abstand zum vorherigen Lauf: {gap_min:.0f} Min." if gap_min is not None else " · erster Lauf")]
    if stats.failed:
        lines += ["", "### Gestörte Quellen"] + [f"- {f}" for f in stats.failed]
    if stats.needs_config:
        lines += ["", "### Quellen übersprungen (Konfiguration fehlt oder robots.txt/Sperre)"] + [f"- {f}" for f in stats.needs_config]
    if stats.source_items:
        zero = sorted(k for k, v in stats.source_items.items() if v == 0)
        lines += ["", "### Funde je Quelle (letzter Zyklus)", "| Quelle | Funde |", "|---|---:|"]
        lines += [f"| {k} | {v}{' ⚠' if v == 0 else ''} |" for k, v in sorted(stats.source_items.items(), key=lambda kv: -kv[1])]
        if zero:
            lines += ["", "⚠ **0 Funde** = Seite erreichbar, aber nichts erkannt (Selektor/Struktur prüfen oder Quelle abschalten): " + ", ".join(zero)]
    if digest_path:
        lines += ["", f"Tagesbericht erzeugt: `{Path(digest_path).name}`"]
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def cmd_test_notify(cfg: AppConfig, args) -> int:
    setup_logging()
    providers = build_providers(cfg.env)
    if not providers:
        print("❌ Kein Provider konfiguriert. Setze mindestens NTFY_TOPIC (siehe README).")
        return 1
    if cfg.env.ntfy_topic:
        ok, why = check_topic(cfg.env.ntfy_topic)
        if not ok:
            print(f"⚠️  {why}")
    mgr = NotificationManager(providers)
    n = Notification(title="[TEST] MESC Pyro Radar funktioniert", priority=4, kind="test", tags=["white_check_mark", "fireworks"],
                     click_url="https://www.feuerwerk-forum.de/",
                     message=f"Quelle: Selbsttest\nRelevanz: 100/100\nErkannt: {fmt_berlin(utcnow())}\nWenn du das liest, ist die Benachrichtigung eingerichtet.")
    ok = mgr.send(n)
    print("✅ gesendet über: " + ", ".join(ok) if ok else "❌ Senden fehlgeschlagen (Details im Log oben).")
    return 0 if ok else 1


def cmd_generate_topic(cfg, args) -> int:
    t = generate_topic()
    print(t)
    print("\nSpeichere das als GitHub-Secret NTFY_TOPIC und abonniere es in der ntfy-App. Teile es mit niemandem:\n"
          "öffentliche ntfy-Topics kann JEDER lesen, der den Namen kennt.")
    return 0


def cmd_digest(cfg: AppConfig, args) -> int:
    setup_logging()
    db = Database(cfg.env.db_path)
    try:
        now = utcnow()
        if args.send:
            notifier = NotificationManager(build_providers(cfg.env), dry_run=cfg.env.dry_run)
            p = maybe_send_digest(db, cfg, notifier, now, force=True, send=True)
        else:
            text, _ = build_digest(db, cfg, now, args.hours)
            p = write_report(text, now)
        print(f"Tagesbericht: {p}")
        print(Path(p).read_text(encoding="utf-8"))
        return 0
    finally:
        db.close()


def cmd_check_sources(cfg: AppConfig, args) -> int:
    setup_logging("WARNING")
    tmp = Path(tempfile.mkdtemp()) / "check.sqlite"
    db = Database(tmp)
    http = make_http(cfg)
    print(f"{'Quelle':26} {'Status':10} {'Funde':>5}  Hinweis")
    bad = 0
    for s in cfg.sources:
        if not s.enabled:
            print(f"{s.id:26} {'aus':10} {'-':>5}  deaktiviert")
            continue
        sc = get_scraper(s, http, db, cfg.keywords)
        r = sc.fetch() if sc else None
        if r is None:
            print(f"{s.id:26} {'FEHLER':10} {'-':>5}  unbekannter Typ")
            bad += 1
            continue
        label = {"ok": "OK", "not_modified": "OK", "skipped": "ÜBERSPRUNG", "blocked": "BLOCKIERT", "error": "FEHLER"}[r.status]
        bad += r.status in ("error", "blocked")
        print(f"{s.id:26} {label:10} {len(r.items):>5}  {r.error or ''}")
    db.close()
    print("\nHinweis: ÜBERSPRUNG = fehlende Konfiguration oder robots.txt; BLOCKIERT/FEHLER = Quelle bitte prüfen oder in sources.yaml abschalten.")
    return 0


def cmd_resolve_channels(cfg: AppConfig, args) -> int:
    """Mit YOUTUBE_API_KEY (empfohlen): Kandidaten MIT Abonnenten-/Videozahl zur Auswahl; ohne Key: Seiten-Auflösung (oft per robots.txt gesperrt)."""
    from app.scrapers.youtube_api import YouTubeApi, YouTubeApiError
    setup_logging("WARNING")
    http = make_http(cfg)
    db = Database(cfg.env.db_path)
    try:
        api = YouTubeApi(cfg.env.youtube_api_key, db) if cfg.env.youtube_api_key else None
        if api is None:
            print("ℹ️  Kein YOUTUBE_API_KEY gesetzt – YouTube sperrt Programme per robots.txt; Auflösung über die Seite kann scheitern.\n"
                  "   Kostenloser Key: README → 'YouTube-Kanäle überwachen'.\n")
        for s in cfg.sources:
            if s.type != "youtube_channel":
                continue
            ref = s.channel_id or s.handle
            try:
                if api and ref:
                    ch = api.channel_by_id(ref) if ref.startswith("UC") and len(ref) == 24 else api.channel_by_handle(ref)
                    if not ch:
                        print(f"- {s.id}: ❌ '{ref}' nicht gefunden")
                        continue
                    ok = title_matches(s.expected_title, ch["title"])
                    print(f"- {s.id}: channel_id={ch['id']}  Titel='{ch['title']}'  Abos={ch['subscribers']}  Videos={ch['videos']}  "
                          f"→ {'passt zu' if ok else 'PASST NICHT zu'} erwartet '{s.expected_title}'")
                elif api and s.expected_title:
                    print(f"- {s.id}: nichts eingetragen – Kandidaten für '{s.expected_title}' (100 API-Einheiten):")
                    for c in api.search_channels(s.expected_title):
                        print(f"    channel_id: \"{c['id']}\"   {c['title']}  ({c['subscribers']} Abos, {c['videos']} Videos)")
                    print("    → passende ID in config/sources.yaml bei diesem Eintrag als channel_id eintragen.")
                elif ref:
                    cid, title, err = resolve_youtube_channel(http, ref)
                    print(f"- {s.id}: " + (f"channel_id={cid}  Titel='{title}'" if cid else f"❌ {err}"))
                else:
                    print(f"- {s.id}: nichts eingetragen und kein API-Key für die Suche.")
            except YouTubeApiError as exc:
                print(f"- {s.id}: ❌ YouTube-API: {exc}")
        return 0
    finally:
        db.close()


def cmd_discover(cfg: AppConfig, args) -> int:
    from app.scrapers.discovery import discover_site
    setup_logging("WARNING")
    if not args.url:
        print("Benutzung: python -m app discover --url https://beispiel.de/")
        return 1
    r = discover_site(make_http(cfg), args.url)
    if not r["ok"]:
        print(f"❌ {r['url']}: {r['error']}")
        return 1
    print(f"Ergebnis für {r['url']}:")
    for k, label in (("feeds", "RSS/Atom-Feeds"), ("sitemaps", "Sitemaps (robots.txt)"), ("youtube", "YouTube-Kanäle"), ("pdfs", "PDF-Links")):
        print(f"- {label}: " + (", ".join(r[k]) if r[k] else "keine"))
    host = args.url.split("/")[2] if "//" in args.url else args.url
    sid = "".join(ch if ch.isalnum() else "_" for ch in host)[:24]
    if r["feeds"]:
        print(f"\nVorlage für config/sources.yaml:\n  - {{id: {sid}, name: \"{host}\", type: rss, url: \"{r['feeds'][0]}\", interval_minutes: 60, priority: 3}}")
    elif r["sitemaps"]:
        print(f"\nVorlage für config/sources.yaml:\n  - {{id: {sid}, name: \"{host}\", type: sitemap, url: \"{r['sitemaps'][0]}\", include_pattern: \"(neuheit|prospekt|katalog)\", interval_minutes: 120, priority: 3}}")
    else:
        print(f"\nVorlage (Link-Überwachung):\n  - {{id: {sid}, name: \"{host}\", type: html_watch, url: \"{args.url}\", interval_minutes: 120, priority: 3, extraction: {{max_links: 40, same_domain_only: true}}}}")
    return 0


def cmd_ai_models(cfg: AppConfig, args) -> int:
    setup_logging("WARNING")
    db = Database(Path(tempfile.mkdtemp()) / "t.sqlite")
    ai = make_ai(cfg, db)
    if ai.client is None:
        print("Kein OPENROUTER_API_KEY gesetzt – KI aus, deterministischer Modus.")
        return 0
    ch = ai.ensure_models()
    print(f"Primär:   {ch.primary}\nFallback: {ch.fallback}\nGrund:    {ch.reason}\nKandidaten: {', '.join(ch.candidates)}")
    return 0


def cmd_ai_selftest(cfg: AppConfig, args) -> int:
    setup_logging("WARNING")
    db = Database(cfg.env.db_path)
    try:
        ai = make_ai(cfg, db)
        if ai.client is None:
            print("Kein OPENROUTER_API_KEY gesetzt.")
            return 1
        for row in selftest(ai, args.models):
            print(json.dumps(row, ensure_ascii=False))
        return 0
    finally:
        db.close()


def cmd_status(cfg: AppConfig, args) -> int:
    db = Database(cfg.env.db_path)
    try:
        print(f"Funde gesamt: {db.count_items()}")
        for r in db.conn.execute("SELECT * FROM source_state ORDER BY source_id"):
            print(f"{r['source_id']:26} zuletzt={r['last_polled_at'] or '-'} Läufe={r['total_checks']} Fehler={r['total_errors']} (in Folge {r['consecutive_failures']}) "
                  f"Funde={r['items_discovered']} Ø{r['avg_response_ms']:.0f}ms {r['last_error'] or ''}")
        n_prod = db.conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        print(f"Bekannte Produkte: {n_prod}")
        used = int(db.kv_get(f"ai_calls:{utcnow().strftime('%Y-%m-%d')}", "0") or 0)
        ai = make_ai(cfg, db)
        print(f"KI-Anfragen heute (UTC): {used}/{ai.daily_budget()} (Konto-Typ: {ai.tier()})")
        return 0
    finally:
        db.close()


COMMANDS = {"run": cmd_run, "test-notify": cmd_test_notify, "generate-topic": cmd_generate_topic, "digest": cmd_digest,
            "check-sources": cmd_check_sources, "resolve-channels": cmd_resolve_channels, "ai-models": cmd_ai_models,
            "ai-selftest": cmd_ai_selftest, "status": cmd_status, "discover": cmd_discover}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", default="run", choices=COMMANDS)
    ap.add_argument("--dry-run", action="store_true", help="nichts senden, nur loggen")
    ap.add_argument("--send", action="store_true", help="(digest) Bericht auch versenden")
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--models", type=int, default=2, help="(ai-selftest) Anzahl Modelle")
    ap.add_argument("--url", default="", help="(discover) Seiten-URL")
    args = ap.parse_args(argv)
    cfg = load_config()
    return COMMANDS[args.command](cfg, args)


if __name__ == "__main__":
    sys.exit(main())
