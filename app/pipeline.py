"""Ein Überwachungszyklus: abfragen -> inkrementell speichern -> bewerten -> (KI) -> benachrichtigen."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.config import AppConfig
from app.database import Database
from app.intelligence import content_ideas, relevance, trend_analyzer
from app.intelligence.emerging import detect_emerging
from app.intelligence.opportunity import compute_opportunity, fallback_brief, youtube_search_url
from app.intelligence.ai_analyzer import AIAnalyzer
from app.intelligence.classifier import classify, status_hint
from app.intelligence.products import extract_products
from app.models import CATEGORY_LABELS_DE, CONFIDENCE_LABELS_DE, AIItemResult, RawItem, Source
from app.notifications.base import (PRIORITY_BY_BAND, TAGS_BY_BAND, Notification, format_item_message)
from app.notifications.manager import NotificationManager
from app.scrapers import get_scraper
from app.scrapers.forum import fetch_latest_posts
from app.scrapers.youtube_api import YouTubeApi
from app.utils.deduplication import content_hash, find_related, item_id, topic_key, topic_tokens
from app.utils.helpers import from_iso, in_season, to_iso, truncate, utcnow
from app.utils.youtube_meta import oembed_lookup
from app.utils.http import HttpClient

log = logging.getLogger("radar.pipeline")


@dataclass
class RunStats:
    polled: int = 0
    skipped_not_due: int = 0
    failed: list[str] = field(default_factory=list)
    needs_config: list[str] = field(default_factory=list)
    new_items: int = 0
    updated_items: int = 0
    baseline_items: int = 0
    scored: int = 0
    notified: int = 0
    notify_failed: int = 0
    ai: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    source_items: dict = field(default_factory=dict)       # Funde je Quelle im Zyklus (0 = Selektor/Struktur prüfen)


@dataclass
class Event:
    kind: str                       # new | update | seen | baseline
    item_id: str
    source: Source
    raw: RawItem
    reply_delta: int = 0
    content_changed: bool = False
    new_thread: bool = False
    revived: bool = False
    duplicate_of: str | None = None
    products: list = field(default_factory=list)      # [(name, anzahl_quellenfamilien, erstmals_gesehen)]


class Pipeline:
    def __init__(self, cfg: AppConfig, db: Database, http: HttpClient, notifier: NotificationManager,
                 ai: AIAnalyzer, now_fn=utcnow):
        self.cfg, self.db, self.http, self.notifier, self.ai, self.now_fn = cfg, db, http, notifier, ai, now_fn
        self.s = cfg.settings
        self.stats = RunStats()
        self.sources = {s.id: s for s in cfg.sources}
        self.deep_used = 0
        self.oembed_used = 0
        key = getattr(cfg.env, "youtube_api_key", "")
        self.youtube_api = YouTubeApi(key, db, daily_units=int((cfg.settings.youtube_api or {}).get("daily_units", 8000))) if key else None
        self._monitored: bool | None = None

    # ------------------------------------------------------------------ Planung
    def _due(self, src: Source, now: datetime, fast_only: bool = False) -> bool:
        st = self.db.get_source_state(src.id)
        if st["blocked_until"] and from_iso(st["blocked_until"]) > now:
            return False
        if fast_only and not src.fast:
            return False
        if not st["last_polled_at"]:
            return True
        if fast_only:     # Turbo-Lane: kurzer Takt, nur für leichte Feeds (ETag/If-Modified-Since halten die Last minimal)
            interval = timedelta(seconds=int((self.s.loop or {}).get("fast_interval_seconds", 120)))
        else:
            interval = timedelta(minutes=max(10, src.interval_minutes * self._season_factor(src, now)))
        fails = st["consecutive_failures"] or 0
        if fails:
            interval = min(interval * (2 ** min(fails, 4)), timedelta(hours=6))
        grace = timedelta(seconds=min(90.0, interval.total_seconds() * 0.1))      # Toleranz für Start-Jitter, proportional zum Intervall
        return now - from_iso(st["last_polled_at"]) >= interval - grace

    def _season_factor(self, src: Source, now: datetime) -> float:
        """In der Saison (Standard 15.10.-05.01.) öfter, außerhalb seltener abfragen -> weniger Last auf fremden Servern."""
        cfg = self.s.season or {}
        if not src.seasonal or not cfg:
            return 1.0
        in_s = in_season(now, cfg)
        return float(cfg.get("in_factor", 0.5) if in_s else cfg.get("off_factor", 2.0))

    # ------------------------------------------------------------------ Hauptablauf
    def run(self, fast_only: bool = False) -> RunStats:
        now = self.now_fn()
        if self.db.recovered:
            self.stats.notes.append("Datenbank war beschädigt und wurde neu angelegt – stiller Neuaufbau (Baseline).")
        events: list[Event] = []
        for src in self.cfg.sources:
            if not src.enabled:
                continue
            if not self._due(src, now, fast_only):
                self.stats.skipped_not_due += 1
                continue
            events += self._poll(src, now)
        self._process(events, now)
        self._trends(now)
        self._health_alerts(now)
        self.stats.ai = vars(self.ai.stats)
        return self.stats

    # ------------------------------------------------------------------ Quelle abfragen
    def _poll(self, src: Source, now: datetime) -> list[Event]:
        scraper = get_scraper(src, self.http, self.db, self.cfg.keywords, self.youtube_api)
        if scraper is None:
            self.stats.failed.append(f"{src.id}: unbekannter Typ {src.type}")
            return []
        self.stats.polled += 1
        res = scraper.fetch()
        st = self.db.get_source_state(src.id)
        self.db.record_source_run(src.id, res.status in ("ok", "not_modified"), getattr(self.http, "last_elapsed_ms", 0.0) or 0.0, len(res.items))
        fields: dict = {"last_polled_at": to_iso(now), "last_error": res.error}
        if res.status in ("ok", "not_modified"):
            self.stats.source_items[src.id] = len(res.items)
        events: list[Event] = []
        if res.status in ("ok", "not_modified"):
            fields.update(consecutive_failures=0, last_success_at=to_iso(now))
            if res.etag:
                fields["etag"] = res.etag
            if res.last_modified:
                fields["last_modified"] = res.last_modified
            baseline = not st["baseline_done"] and self.s.bootstrap_silent
            max_id_before = self.db.max_numeric_id(src.fam)
            gap_h = ((now - from_iso(st["last_polled_at"])).total_seconds() / 3600.0) if st["last_polled_at"] else None
            try:
                with self.db.tx():
                    for raw in res.items:
                        ev = self._ingest(raw, src, now, baseline, max_id_before, gap_h)
                        if ev:
                            events.append(ev)
            except Exception as exc:  # noqa: BLE001
                log.exception("Ingest für %s fehlgeschlagen", src.id)
                self.stats.failed.append(f"{src.id}: Ingest {type(exc).__name__}")
                events = []
            if res.status == "ok":
                fields["baseline_done"] = 1
                if res.page_hash:
                    fields["page_hash"] = res.page_hash
        elif res.status == "skipped":
            self.stats.needs_config.append(f"{src.id}: {res.error}")
            fields["consecutive_failures"] = st["consecutive_failures"] or 0
            if res.error and "robots" in res.error.lower():      # robots.txt ändert sich selten: 24 h Pause statt Dauer-Versuch
                fields["blocked_until"] = to_iso(now + timedelta(hours=24))
        else:
            fields["consecutive_failures"] = (st["consecutive_failures"] or 0) + 1
            self.stats.failed.append(f"{src.id}: {res.error}")
            if res.status == "blocked":
                # Eskalierende Pause: 6 h, 12 h, 24 h ... höchstens 7 Tage. Bots werden ausgesperrt -> nie umgehen (kein UA-Tausch, kein Proxy).
                pause = min(timedelta(days=7), timedelta(hours=6) * (2 ** min(st["consecutive_failures"] or 0, 5)))
                fields["blocked_until"] = to_iso(now + pause)
                log.warning("%s verweigert automatisierten Zugriff – %d h Pause, kein Umgehungsversuch", src.id, int(pause.total_seconds() // 3600))
        self.db.update_source_state(src.id, **fields)
        return events

    # ------------------------------------------------------------------ Ingest
    def _ingest(self, raw: RawItem, src: Source, now: datetime, baseline: bool, max_id_before: int,
                poll_gap_h: float | None = None) -> Event | None:
        iid = item_id(src.fam, raw.external_id)
        row = self.db.get_item(iid)
        chash = content_hash(raw.title, raw.text)
        if raw.extra.get("enrichment_only"):
            if row is None:
                return None
            fields: dict = {}
            if raw.view_count is not None:
                fields["view_count"] = raw.view_count
            if fields:
                self.db.update_item(iid, **fields)
                self.db.add_snapshot(iid, now, raw.reply_count if raw.reply_count is not None else row["reply_count"],
                                     raw.view_count, row["content_hash"])
            return None
        if row is None:
            numeric = raw.external_id.isdigit()
            new_thread = raw.kind == "thread" and numeric and int(raw.external_id) > max_id_before and max_id_before > 0
            if raw.kind == "thread" and max_id_before == 0:
                new_thread = not baseline
            revived = raw.kind == "thread" and not new_thread and not baseline
            cats = classify(raw, src, self.cfg.keywords, [])
            tokens = topic_tokens(raw.title, self.cfg.keywords.stopwords)
            dup = self.db.conn.execute("SELECT id FROM items WHERE content_hash=? AND id!=? LIMIT 1", (chash, iid)).fetchone()
            status = "baseline" if baseline else ("suppressed" if dup else "pending")
            self.db.insert_item(
                id=iid, source_id=src.id, source_name=src.name, source_category=",".join(src.categories),
                family=src.fam, kind=raw.kind, url=raw.url, canonical_url=raw.url, external_id=raw.external_id,
                title=raw.title, author=raw.author, published_at=to_iso(raw.published_at),
                first_seen_at=to_iso(now), last_seen_at=to_iso(now), last_updated_at=to_iso(now),
                text=raw.text, content_hash=chash, categories=json.dumps(cats), notif_status=status,
                reply_count=raw.reply_count, view_count=raw.view_count,
                reply_count_notified=raw.reply_count or 0 if baseline else 0,
                topic_key=topic_key(tokens),
                flags=json.dumps({"new_thread": bool(new_thread), "revived": revived, "poll_gap_h": poll_gap_h,
                                  "youtube_ids": raw.youtube_ids, "extra": raw.extra}),
            )
            self.db.add_snapshot(iid, now, raw.reply_count, raw.view_count, chash)
            prods = []
            for pr in extract_products(raw.title, raw.text, self.cfg.keywords.brands, set(self.cfg.keywords.retailers)):
                n_fam, is_new_prod = self.db.record_product_mention(pr, iid, src.fam, now)
                prods.append((pr["canonical_name"], n_fam, is_new_prod))
            if baseline:
                self.stats.baseline_items += 1
                return None
            self.stats.new_items += 1
            return Event("new", iid, src, raw, new_thread=bool(new_thread), revived=revived,
                         duplicate_of=dup["id"] if dup else None, products=prods)
        # bekannter Fund: Änderungen erkennen
        delta = 0
        if raw.reply_count is not None:
            delta = max(0, raw.reply_count - (row["reply_count"] or 0))
        changed = chash != row["content_hash"] and raw.kind in ("thread", "page_change", "video")
        fields = {"last_seen_at": to_iso(now)}
        if raw.reply_count is not None:
            fields["reply_count"] = raw.reply_count
        if raw.view_count is not None:
            fields["view_count"] = raw.view_count
        if delta > 0 or changed:
            fields["last_updated_at"] = to_iso(now)
        if changed:
            fields.update(content_hash=chash, text=raw.text, title=raw.title)
        cats = set(json.loads(row["categories"] or "[]")) | set(classify(raw, src, self.cfg.keywords, []))
        cats.discard("OTHER") if len(cats) > 1 else None
        fields["categories"] = json.dumps(sorted(cats))
        self.db.update_item(iid, **fields)
        last = self.db.last_snapshot(iid)
        stale = last is None or (now - from_iso(last["ts"])) >= timedelta(minutes=30)
        if delta > 0 or changed or stale or (raw.view_count is not None and raw.view_count != row["view_count"]):
            self.db.add_snapshot(iid, now, raw.reply_count if raw.reply_count is not None else row["reply_count"],
                                 raw.view_count if raw.view_count is not None else row["view_count"], chash)
        if row["notif_status"] == "baseline" and (delta > 0 or changed):
            pass  # Baseline-Funde können durch neue Aktivität später relevant werden
        if delta > 0 or changed:
            self.stats.updated_items += 1
            return Event("update", iid, src, raw, reply_delta=delta, content_changed=changed)
        return None

    # ------------------------------------------------------------------ Bewertung + Benachrichtigung
    def _process(self, events: list[Event], now: datetime) -> None:
        if not events:
            self._notify([], now)      # auch ohne neue Funde: liegengebliebene (nicht zugestellte) Meldungen nachliefern
            return
        scfg = self.s.scoring
        p90 = trend_analyzer.reply_baseline_p90(self.db, now, scfg)
        self.cfg.keywords.learned = self.db.active_keywords()
        cands: list[dict] = []
        for ev in events:
            try:
                c = self._score_candidate(ev, now, p90)
                if c:
                    cands.append(c)
            except Exception:  # noqa: BLE001 - ein defekter Fund darf den Lauf nicht stoppen
                log.exception("Bewertung von %s fehlgeschlagen", ev.item_id)
        # ---- KI (nur vielversprechende Funde, nach deterministischem Score sortiert)
        ai_cfg = self.s.ai
        ai_pool = [c for c in cands if c["det"].score >= int(ai_cfg.get("min_det_score", 45))
                   and c["ev"].duplicate_of is None and not c["det"].negative]
        ai_pool.sort(key=lambda c: c["pre_priority"], reverse=True)
        cap = int(ai_cfg.get("max_calls_per_run", 2)) * int(ai_cfg.get("batch_size", 4))
        ai_items = [{"id": c["ev"].item_id, "source": c["ev"].source.name, "title": c["row"]["title"],
                     "text": c["ai_text"], "categories": c["cats"], "replies": c["row"]["reply_count"],
                     "brief": c["pre_priority"] >= 55 and c["is_new"]}
                    for c in ai_pool[:cap]]
        ai_results = self.ai.analyze(ai_items, now) if ai_items else {}
        # ---- Endwerte + Speichern
        for c in cands:
            try:
                self._finalize(c, ai_results.get(c["ev"].item_id), now)
            except Exception:  # noqa: BLE001
                log.exception("Finalisierung von %s fehlgeschlagen", c["ev"].item_id)
        self.stats.scored = len(cands)
        self._notify(cands, now)

    def _score_candidate(self, ev: Event, now: datetime, p90: float) -> dict | None:
        row = self.db.get_item(ev.item_id)
        if row is None:
            return None
        src, raw = ev.source, ev.raw
        cats = json.loads(row["categories"] or "[]")
        flags = json.loads(row["flags"] or "{}")
        scfg = self.s.scoring
        is_new = ev.kind == "new"
        det = relevance.deterministic_relevance(raw, src, cats, self.cfg.keywords, scfg.get("category_weights", {}),
                                                is_new, ev.revived or (flags.get("revived") and not is_new))
        # ---- Deep Fetch: neueste Beiträge heißer Threads (best effort, begrenzt)
        deep = self.s.deep_fetch
        authors: int | None = None
        ai_text = raw.text
        if (deep.get("enabled") and raw.kind == "thread" and det.score >= int(deep.get("min_score", 60))
                and (row["reply_count"] or 0) >= 5 and (ev.reply_delta >= 5 or is_new)
                and self.deep_used < int(deep.get("max_per_cycle", 3))):
            self.deep_used += 1
            posts = fetch_latest_posts(self.http, row["url"], row["reply_count"] or 0, int(deep.get("posts_per_page", 20)))
            if posts:
                authors = len({p["author"] for p in posts if p["author"]})
                ai_text = raw.text + "\n\nNeueste Beiträge:\n" + "\n".join(f"- {p['author']}: {p['text']}" for p in posts[-4:])
        tokens = set(row["topic_key"].split()) if row["topic_key"] else set()
        rel_info = find_related(self.db, ev.item_id, row["family"], tokens, now) if tokens else \
            {"families": set(), "ids": [], "competitor_hit": False}
        # Produkt-Ebene: gleiches Produkt in mehreren unabhängigen Quellen-Familien / erstmals gesehen
        prod_families = max([n - 1 for _, n, _ in ev.products], default=0)
        new_products = [name for name, _, is_new in ev.products if is_new]
        n_related = max(len(rel_info["families"]), prod_families)
        if new_products and is_new:
            det.score = min(100, det.score + 6)
            det.reasons.append("Produkt erstmals gesehen: " + ", ".join(new_products[:2]))
        if prod_families:
            det.reasons.append(f"Produkt in {prod_families + 1} Quellen-Familien erwähnt")
        if raw.kind == "video":
            med = trend_analyzer.channel_median_views(self.db, row["source_id"], ev.item_id, now)
            hype = trend_analyzer.compute_video_hype(self.db, row, now, med, n_related)
        else:
            hype = trend_analyzer.compute_thread_hype(self.db, row, now, scfg, p90, n_related,
                                                      rel_info["competitor_hit"], authors)
        hint = status_hint(row["title"], raw.text, cats, src)
        rel0, status0 = relevance.final_relevance(det, None, cats, hint, ev.revived)
        pre = relevance.priority_score(rel0, hype.score, det, status0, int(scfg.get("instant_floor", 82)), is_new)
        coverage = self._coverage_for(ev, rel_info, now, check_embedded=is_new and pre >= 50)
        return {"ev": ev, "row": row, "cats": cats, "det": det, "hype": hype, "hint": hint, "pre_priority": pre,
                "rel": rel_info, "ai_text": ai_text, "is_new": is_new, "authors": authors, "new_products": new_products,
                "coverage": coverage}

    # ------------------------------------------------------------------ Konkurrenz-Check / Video-Chance
    def _competitors_monitored(self, now: datetime) -> bool:
        """Sind Konkurrenz-Kanäle konfiguriert UND zuletzt erfolgreich abgefragt? Nur dann darf "noch kein Konkurrenzvideo" behauptet werden."""
        if self._monitored is None:
            self._monitored = False
            for sid, src in self.sources.items():
                if src.enabled and src.type == "youtube_channel" and src.role == "competitor":
                    st = self.db.get_source_state(sid)
                    if st["last_success_at"] and now - from_iso(st["last_success_at"]) <= timedelta(hours=6):
                        self._monitored = True
        return self._monitored

    def _coverage_for(self, ev: Event, rel_info: dict, now: datetime, check_embedded: bool) -> list[dict]:
        cov: list[dict] = []
        for vid in rel_info.get("video_ids", []):
            r = self.db.get_item(vid)
            if r:
                pub = from_iso(r["published_at"])
                cov.append({"who": r["source_name"].replace("YouTube: ", ""), "title": r["title"], "url": r["url"],
                            "age_h": ((now - pub).total_seconds() / 3600.0) if pub else None, "kind": "kanal"})
        limit = int((self.s.opportunity or {}).get("oembed_per_cycle", 3))
        if check_embedded:
            for yid in ev.raw.youtube_ids[:2]:
                if self.oembed_used >= limit:
                    break
                self.oembed_used += 1
                meta = oembed_lookup(self.http, self.db, yid)
                cov.append({"who": (meta or {}).get("author") or "unbekannter Kanal", "kind": "thread-video", "age_h": None,
                            "title": ((meta or {}).get("title") or "im Thread verlinktes Video") + " (im Thread verlinkt)",
                            "url": f"https://youtu.be/{yid}"})
        return cov

    def _finalize(self, c: dict, ai: AIItemResult | None, now: datetime) -> None:
        ev, row, det, hype = c["ev"], c["row"], c["det"], c["hype"]
        scfg = self.s.scoring
        cats = list(c["cats"])
        if ai:
            cats = list(dict.fromkeys([*cats, *ai.categories]))
            if len(cats) > 1 and "OTHER" in cats:
                cats.remove("OTHER")
        if hype.score >= 70 and ev.raw.kind == "thread" and "VIRAL_DISCUSSION" not in cats:
            cats.append("VIRAL_DISCUSSION")
        if ev.raw.kind == "video" and hype.score >= 60 and "YOUTUBE_TREND" not in cats:
            cats.append("YOUTUBE_TREND")
        rel, status = relevance.final_relevance(det, ai, cats, c["hint"], ev.revived)
        pri = relevance.priority_score(rel, hype.score, det, status, int(scfg.get("instant_floor", 82)), c["is_new"])
        if ev.duplicate_of:
            pri = min(pri, 40)
        if pri >= int(scfg.get("interesting", 55)) and "CONTENT_OPPORTUNITY" not in cats and \
                set(cats) & {"NEW_FIREWORKS_RELEASE", "PRODUCT_NEWS", "BROCHURE_OR_PROSPECTUS", "MANUFACTURER_ANNOUNCEMENT"}:
            cats.append("CONTENT_OPPORTUNITY")
        opp, titles, urgent = content_ideas.fallback_ideas(row["title"], cats, det.matched_brands, det.matched_retailers,
                                                           c["rel"]["competitor_hit"], now)
        if ai and ai.mesc_opportunity and ai.mesc_opportunity.lower() not in ("keine", "unklar", ""):
            opp = ai.mesc_opportunity
        if ai and ai.video_titles:
            titles = ai.video_titles
        why = ai.why_relevant if ai and ai.why_relevant else "; ".join(det.reasons[:4])
        analysis = {
            "reasons": det.reasons, "det_score": det.score, "hype_explanation": hype.explanation,
            "hype_details": hype.details, "related_ids": c["rel"]["ids"], "competitor_covered": c["rel"]["competitor_hit"],
            "ai": ai.model_dump() if ai else None, "why": why, "time_sensitive": bool(urgent or (ai and ai.time_sensitive)),
            "status_hint": c["hint"], "new_products": c.get("new_products", []), "reply_delta": ev.reply_delta, "event": ev.kind, "update_content": ev.content_changed,
        }
        ocfg = self.s.opportunity or {}
        vopp = compute_opportunity(
            priority=pri, hype=hype.score, categories=cats, status=status, published_at=row["published_at"], now=now,
            coverage=c.get("coverage", []), monitored=self._competitors_monitored(now), is_new=c["is_new"],
            new_products=c.get("new_products", []), title=row["title"], brands=det.matched_brands,
            retailers=det.matched_retailers, scoop_score=int(ocfg.get("scoop_score", 82)))
        if ai and (ai.hook_de or ai.talking_points):
            brief = {"hook": ai.hook_de or row["title"], "talking_points": ai.talking_points, "short_idea": ai.short_idea_de,
                     "verify": ai.verify_before_publish or vopp.checklist, "thumbnail_text": ai.thumbnail_text_de, "ai": True}
        else:
            brief = fallback_brief(row["title"], ev.raw.extra, c.get("new_products", []), det.matched_brands, det.matched_retailers)
            brief["verify"] = vopp.checklist
            brief["ai"] = False
        analysis["opportunity"] = vopp.as_dict()
        analysis["brief"] = brief
        summary = ai.summary_de if ai and ai.summary_de else truncate(row["text"], 300)
        self.db.update_item(
            ev.item_id, categories=json.dumps(cats), relevance_score=rel, hype_score=hype.score, priority_score=pri,
            hype_basis=hype.basis, confidence=status, ai_summary=summary if ai else "", opportunity=opp,
            video_titles=json.dumps(titles, ensure_ascii=False), urgency=(ai.urgency if ai else ("high" if det.instant else "low")),
            ai_model=self.ai._last_model if ai else "", video_score=vopp.score, analysis=json.dumps(analysis, ensure_ascii=False))
        c.update(cats=cats, rel_final=rel, status=status, priority=pri, summary=summary, summary_is_ai=bool(ai),
                 opp=opp, why=why, vopp=vopp, brief=brief)
        if ai:
            for kw in ai.suggested_keywords:
                self.db.bump_keyword(kw)
        if pri >= 70:   # Wörter aus Titeln erfolgreicher Funde als Kandidaten lernen
            for tok in [t for t in row["topic_key"].split() if len(t) >= 5 and (any(ch.isdigit() for ch in t) or t.isalpha())][:4]:
                self.db.bump_keyword(tok)

    # ------------------------------------------------------------------ Benachrichtigen
    def _notify(self, cands: list[dict], now: datetime) -> None:
        ncfg = self.s.notifications
        min_score = int(self.s.scoring.get("notify_min_score", 75))
        ocfg = self.s.opportunity or {}
        vthr, vmin = int(ocfg.get("notify_video_score", 80)), int(ocfg.get("min_priority_for_video_push", 55))
        todo: list[tuple[int, str, dict]] = []
        for c in cands:
            if "priority" not in c:
                continue
            ev, row = c["ev"], self.db.get_item(c["ev"].item_id)
            if row["notif_status"] in ("suppressed",):
                continue
            kind = None
            vopp = c.get("vopp")
            video_push = bool(vopp and vopp.score >= vthr and c["priority"] >= vmin)
            c["video_push"] = video_push
            if row["notif_status"] in ("pending", "baseline") and (c["priority"] >= min_score or video_push):
                kind = "new"
            elif row["notif_status"] == "notified" and ev.reply_delta > 0:
                since = (row["reply_count"] or 0) - (row["reply_count_notified"] or 0)
                last = self.db.last_notification(ev.item_id)
                cooled = last is None or now - from_iso(last["sent_at"]) >= timedelta(minutes=int(ncfg.get("update_cooldown_minutes", 180)))
                if since >= int(ncfg.get("update_min_new_replies", 25)) and c["priority"] >= int(ncfg.get("update_min_score", 70)) and cooled:
                    kind = "update"
            if kind == "new":
                max_age = timedelta(hours=int(ncfg.get("max_alert_age_hours", 72)))
                ref = from_iso(row["published_at"]) if ev.kind == "new" and row["published_at"] else from_iso(row["last_updated_at"])
                if ref and now - ref > max_age:
                    self.db.update_item(ev.item_id, notif_status="stale")     # zu alt für Push -> erscheint nur im Tagesbericht
                    kind = None
            if kind == "new":
                # Story-Deduplizierung: dieselbe Meldung aus anderer Quelle nicht nochmal pushen (außer: Gerücht jetzt bestätigt)
                dup = self._related_notified(c, now)
                if dup is not None:
                    if dup["confidence"] in ("rumor", "speculation") and c["status"] == "confirmed":
                        c["upgrade_note"] = (f"BESTÄTIGT – zuvor gemeldet als {CONFIDENCE_LABELS_DE.get(dup['confidence'], dup['confidence'])}: "
                                             f"{truncate(dup['title'], 70)}")
                    else:
                        self.db.update_item(ev.item_id, notif_status="suppressed")
                        log.info("Story bereits gemeldet (%s) – kein zweiter Push für %s", dup["id"][:8], ev.item_id[:8])
                        kind = None
            if kind:
                rank = max(c["priority"], vopp.score if c.get("video_push") and vopp else 0)
                todo.append((rank, kind, c))
        todo += self._retry_pending(now, [c["ev"].item_id for c in cands], collect=True)
        todo.sort(key=lambda t: t[0], reverse=True)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        sent_today = self.db.pushes_since(day_start)
        per_run, per_day = int(ncfg.get("max_pushes_per_run", 5)), int(ncfg.get("max_pushes_per_day", 30))
        if not self.notifier.providers and not self.notifier.dry_run and todo:
            self.stats.notes.append("Keine Benachrichtigungs-Provider konfiguriert – Funde bleiben 'pending'.")
        sent_run, overflow = 0, []
        for pri, kind, c in todo:
            if sent_run >= per_run or sent_today + sent_run >= per_day:
                overflow.append(c)
                continue
            n = self._build_notification(c, kind, now)
            ok = self.notifier.send(n) if self.notifier.providers or self.notifier.dry_run else []
            if ok:
                sent_run += 1
                self.stats.notified += 1
                self.db.record_notification(c["ev"].item_id, kind, n.level, ok, pri, c["row"]["reply_count"], now)
                row = self.db.get_item(c["ev"].item_id)
                self.db.update_item(c["ev"].item_id, notif_status="notified", reply_count_notified=row["reply_count"] or 0)
            else:
                self.stats.notify_failed += 1
        if overflow:
            # Sammelhinweis statt Spam; die Funde bleiben für den Tagesbericht sichtbar
            titles = "\n".join(f"• [{c['priority']}] {truncate(c['row']['title'], 70)}" for c in overflow[:6])
            ok = self.notifier.send(Notification(
                title=f"+{len(overflow)} weitere wichtige Funde (Limit erreicht)", message=titles, priority=3, kind="system", tags=["package"]))
            for c in overflow:
                self.db.update_item(c["ev"].item_id, notif_status="suppressed")
            if ok:
                self.db.record_notification(None, "system", "overflow", ok, None, None, now)

    def _related_notified(self, c: dict, now: datetime):
        """Ein bereits innerhalb von 24 h gemeldeter Fund zur selben Story (andere Quellen-Familie)? -> Zeile oder None."""
        for rid in c.get("rel", {}).get("ids", []):
            r = self.db.get_item(rid)
            if r and r["notif_status"] == "notified":
                last = self.db.last_notification(rid, "new")
                if last and now - from_iso(last["sent_at"]) <= timedelta(hours=24):
                    return r
        return None

    def _trends(self, now: datetime) -> None:
        """Frühwarnung: Begriff taucht plötzlich in mehreren neuen Funden auf (max. 1 Meldung/Lauf, je Begriff 1x pro 24 h)."""
        tcfg = self.s.trends or {}
        if not tcfg.get("enabled", True) or not (self.notifier.providers or self.notifier.dry_run):
            return
        sent = 0
        for t in detect_emerging(self.db, now, tcfg, self.cfg.keywords):
            if sent >= int(tcfg.get("max_per_run", 1)):
                break
            last = self.db.kv_get(f"trend:{t['token']}")
            if last and now - from_iso(last) < timedelta(hours=24):
                continue
            msg = (f"Begriff: {t['token']}\n{t['count']} neue Funde aus {t['families']} Quellen-Familie(n) in {tcfg.get('window_hours', 6)} Std. "
                   f"(≈{t['ratio']}× so häufig wie üblich)\n" + "\n".join(f"• {truncate(x, 80)}" for x in t["titles"]) +
                   "\n\nKein einzelner Fund erreichte die Push-Schwelle – das Thema gewinnt aber an Fahrt. Prüfen, ob sich ein Video lohnt.")
            n = Notification(title=f"[TREND] „{t['token']}“: {t['count']} neue Funde in {tcfg.get('window_hours', 6)} Std.", message=msg,
                             priority=3, click_url=t["urls"][0], tags=["chart_with_upwards_trend"], kind="trend", level="TREND",
                             actions=[("YouTube-Check (neueste)", youtube_search_url(t["token"] + " Feuerwerk"))])
            ok = self.notifier.send(n)
            if ok:
                sent += 1
                self.db.kv_set(f"trend:{t['token']}", to_iso(now) or "")
                self.db.record_notification(None, "trend", "TREND", ok, None, None, now)

    def _retry_pending(self, now: datetime, exclude: list[str], collect: bool = False):
        """Nicht zugestellte, noch frische Funde (z. B. Provider kurz ausgefallen) erneut versuchen."""
        min_score = int(self.s.scoring.get("notify_min_score", 75))
        rows = self.db.conn.execute(
            "SELECT id FROM items WHERE notif_status='pending' AND priority_score>=? AND first_seen_at>=? ORDER BY priority_score DESC LIMIT 5",
            (min_score, to_iso(now - timedelta(hours=12)))).fetchall()
        out = []
        for r in rows:
            if r["id"] in exclude:
                continue
            row = self.db.get_item(r["id"])
            an = json.loads(row["analysis"] or "{}")
            fake = {"ev": Event("new", row["id"], self.sources.get(row["source_id"]) or next(iter(self.sources.values())),
                                RawItem(source_id=row["source_id"], external_id=row["external_id"], url=row["url"], title=row["title"])),
                    "row": row, "cats": json.loads(row["categories"] or "[]"), "priority": row["priority_score"],
                    "rel_final": row["relevance_score"], "status": row["confidence"], "summary": row["ai_summary"] or truncate(row["text"], 300),
                    "summary_is_ai": bool(row["ai_summary"]), "opp": row["opportunity"], "why": an.get("why", ""),
                    "hype": trend_analyzer.HypeResult(row["hype_score"], row["hype_basis"] or "none")}
            out.append((row["priority_score"], "new", fake))
        return out if collect else None

    @staticmethod
    def _fmt_age(minutes: float) -> str:
        return f"{int(minutes)} Min." if minutes < 90 else f"{minutes / 60:.1f} Std."

    def _build_notification(self, c: dict, kind: str, now: datetime) -> Notification:
        row = self.db.get_item(c["ev"].item_id)
        band = relevance.band(c["priority"], self.s.scoring)
        cats = c["cats"]
        label = CATEGORY_LABELS_DE.get(cats[0], cats[0]) if cats else "Fund"
        an = json.loads(row["analysis"] or "{}")
        vo, brief = an.get("opportunity"), an.get("brief") or {}
        ocfg = self.s.opportunity or {}
        vthr = int(ocfg.get("notify_video_score", 80))
        upd = c.get("upgrade_note", "")
        if kind == "update":
            since = (row["reply_count"] or 0) - (row["reply_count_notified"] or 0)
            upd = f"+{since} neue Antworten seit der letzten Meldung (jetzt {row['reply_count']})"
        np = an.get("new_products") or []
        extra: list[str] = []
        actions: list[tuple[str, str]] = []
        scoop = bool(vo and vo.get("scoop") and kind == "new")
        if vo and kind == "new":
            extra.append(f"VIDEO-CHANCE: {vo['score']}/100 · Zeitfenster: {vo['window']}")
            extra.append(vo["coverage_label"])
            if vo.get("age_minutes") is not None:
                extra.append(f"Alter beim Fund: {self._fmt_age(vo['age_minutes'])}")
            if vo["score"] >= vthr:
                if brief.get("hook"):
                    extra.append(f"Hook: {truncate(brief['hook'], 150)}")
                if brief.get("talking_points"):
                    extra.append("Punkte: " + " · ".join(truncate(p, 70) for p in brief["talking_points"][:3]))
                if brief.get("verify"):
                    extra.append("Vor Veröffentlichung prüfen: " + " · ".join(truncate(p, 60) for p in brief["verify"][:3]))
                if brief.get("short_idea"):
                    extra.append(f"Short: {truncate(brief['short_idea'], 120)}")
            if vo.get("yt_query"):
                actions.append(("YouTube-Check (neueste)", youtube_search_url(vo["yt_query"])))
        tag = "UPDATE · " if kind == "update" else ("SCOOP · " if scoop else ("VIDEO-CHANCE · " if (vo and c.get("video_push") and c["priority"] < int(self.s.scoring.get("notify_min_score", 75))) else ""))
        title = f"[{tag}{band}] {label}: {truncate(row['title'], 70)}"
        msg = format_item_message(
            source=row["source_name"], title=row["title"], categories=cats, score=c["priority"], hype=c["hype"].score,
            hype_basis=c["hype"].basis, status=c["status"], why=c["why"], summary=c["summary"],
            summary_is_ai=c["summary_is_ai"], opportunity=c["opp"] if kind == "new" else "", url=row["url"],
            detected=from_iso(row["first_seen_at"]) if kind == "new" else now,
            update_note=upd or (("Neues Produkt: " + ", ".join(np[:2])) if np else ""), extra_lines=extra)
        prio = 5 if scoop else PRIORITY_BY_BAND.get(band, 3)
        return Notification(title=title, message=msg, priority=prio, click_url=row["url"], actions=actions,
                            tags=(["rotating_light", "movie_camera"] if scoop else TAGS_BY_BAND.get(band, [])), kind=kind, level=band,
                            item_id=row["id"], score=c["priority"])

    # ------------------------------------------------------------------ Quellen-Gesundheit
    def _health_alerts(self, now: datetime) -> None:
        limit = int(self.s.notifications.get("system_alert_after_failures", 6))
        bad = []
        for sid, src in self.sources.items():
            if not src.enabled:
                continue
            st = self.db.get_source_state(sid)
            # Push nur für Quellen, die schon einmal funktioniert haben ("ist kaputt gegangen");
            # nie funktionierende (z. B. ungeprüfte URLs) erscheinen nur im Tagesbericht.
            if (st["consecutive_failures"] or 0) >= limit and st["last_success_at"]:
                last = self.db.kv_get(f"sysalert:{sid}")
                if not last or now - from_iso(last) >= timedelta(hours=24):
                    bad.append((sid, st["last_error"]))
        if bad and (self.notifier.providers or self.notifier.dry_run):
            msg = "\n".join(f"• {sid}: {truncate(err or 'unbekannt', 80)}" for sid, err in bad)
            ok = self.notifier.send(Notification(title=f"Quelle(n) dauerhaft gestört ({len(bad)})", message=msg,
                                                 priority=2, kind="system", tags=["warning"]))
            if ok:
                for sid, _ in bad:
                    self.db.kv_set(f"sysalert:{sid}", to_iso(now))
