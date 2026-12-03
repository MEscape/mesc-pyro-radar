"""Klassifikation, deterministische Relevanz, Hype-Score, Dedup, Ideen."""
import json
from datetime import timedelta

from app.intelligence import relevance, trend_analyzer
from app.intelligence.classifier import classify, status_hint
from app.intelligence.content_ideas import fallback_ideas
from app.models import RawItem, Source
from app.utils.deduplication import content_hash, find_related, item_id, jaccard, topic_key, topic_tokens
from tests.conftest import Clock


def _raw(title, text="", **kw):
    return RawItem(source_id="forum_all", external_id=kw.pop("eid", "1"), url="https://x/1", title=title, text=text, kind=kw.pop("kind", "thread"), **kw)


def _src(**kw):
    return Source(id=kw.pop("id", "forum_all"), name="Forum", type="forum_rss", priority=kw.pop("priority", 4), **kw)


# ------------------------------------------------------------------ Klassifikation
def test_classification_multi_category(cfg):
    cats = classify(_raw("Lidl Prospekt 2026 mit Neuheiten von Funke"), _src(), cfg.keywords)
    assert {"BROCHURE_OR_PROSPECTUS", "RETAILER_NEWS", "NEW_FIREWORKS_RELEASE"} <= set(cats)
    assert classify(_raw("Verbot von Feuerwerk: Bundesrat berät"), _src(), cfg.keywords) == ["REGULATORY_NEWS"]
    assert classify(_raw("Hallo zusammen", "ich bin neu im Forum"), _src(), cfg.keywords) == ["OTHER"]
    comp = classify(_raw("Mein Vlog", kind="video"), _src(role="competitor"), cfg.keywords)
    assert "COMPETITOR_CONTENT" in comp and "PRODUCT_VIDEO" in comp


def test_status_hints(cfg):
    s = _src()
    assert status_hint("Gerücht: Argento mit neuer Serie", "", [], s) == "rumor"
    assert status_hint("Spekulation zu 2027", "", [], s) == "speculation"
    assert status_hint("Lidl Prospekt", "", ["BROCHURE_OR_PROSPECTUS"], s) == "unclear"
    assert status_hint("X", "", [], _src(id="forum_sponsoren")) == "advertisement"


# ------------------------------------------------------------------ Relevanz
def _score(cfg, title, text="", new=True, src=None, **kw):
    src = src or _src()
    raw = _raw(title, text, **kw)
    cats = classify(raw, src, cfg.keywords)
    det = relevance.deterministic_relevance(raw, src, cats, cfg.keywords, cfg.settings.scoring["category_weights"], new, not new)
    rel, status = relevance.final_relevance(det, None, cats, status_hint(title, text, cats, src), not new)
    return relevance.priority_score(rel, 0, det, status, 82, new), det, cats


def test_relevance_ranking_matches_expectation(cfg):
    brochure, d1, _ = _score(cfg, "Lidl Feuerwerk Prospekt 2026/27 ist da")
    release, _, _ = _score(cfg, "Funke Neuheiten 2026 – erste Bilder")
    smalltalk, _, _ = _score(cfg, "Wie war euer Tag?")
    sale, d2, _ = _score(cfg, "Verkaufe Explo-Funkzündanlage")
    assert d1.instant and brochure >= 82                    # Prospekt einer großen Kette -> Mindestscore
    assert release >= 70 and smalltalk < 30 and sale < 30
    assert d2.negative


def test_ai_blending_and_status_penalties(cfg):
    from app.models import AIItemResult
    _, det, cats = _score(cfg, "Funke Neuheiten 2026")
    conf = AIItemResult(id="a", relevance=95, status="confirmed")
    spec = AIItemResult(id="a", relevance=95, status="speculation")
    r1, _ = relevance.final_relevance(det, conf, cats, "unclear", False)
    r2, s2 = relevance.final_relevance(det, spec, cats, "unclear", False)
    assert r1 > r2 and s2 == "speculation"                  # Spekulation wird nie wie Bestätigtes bewertet
    assert relevance.band(92, cfg.settings.scoring) == "BREAKING" and relevance.band(76, cfg.settings.scoring) == "HIGH PRIORITY"
    assert relevance.band(60, cfg.settings.scoring) == "INTERESTING" and relevance.band(10, cfg.settings.scoring) == "ARCHIVE"


def test_hype_does_not_lift_irrelevant_items(cfg):
    _, det, _ = _score(cfg, "Off-Topic Wetterthread")
    assert relevance.priority_score(10, 100, det, "unclear", 82, True) < 40


# ------------------------------------------------------------------ Hype
def _mk_item(db, clock, iid="t1", replies=0, new_thread=True, first_seen=None):
    db.insert_item(id=iid, source_id="s", source_name="S", family="f", url="u", canonical_url="u", external_id=iid, title="T",
                   first_seen_at=(first_seen or clock()).isoformat(), last_seen_at=clock().isoformat(),
                   last_updated_at=clock().isoformat(), content_hash="h", reply_count=replies,
                   flags=json.dumps({"new_thread": new_thread}))
    return db.get_item(iid)


def test_hype_measured_growth_beats_total_history(cfg, db):
    clock = Clock()
    # A: uralter Thread mit riesigem Gesamtwert, aber KEINE aktuelle Aktivität
    old_first = clock() - timedelta(days=900)
    a = _mk_item(db, clock, "old", replies=5000, new_thread=False, first_seen=old_first)
    db.add_snapshot("old", clock() - timedelta(hours=2), 5000, 200000, "h")
    db.add_snapshot("old", clock(), 5000, 200000, "h")
    a = db.get_item("old")
    # B: neuer Thread, der in 30 Minuten 40 Antworten bekommt
    b = _mk_item(db, clock, "hot", replies=2, new_thread=True)
    db.add_snapshot("hot", clock(), 2, None, "h")
    clock.advance(minutes=30)
    db.update_item("hot", reply_count=42)
    db.add_snapshot("hot", clock(), 42, None, "h")
    b = db.get_item("hot")
    p90 = trend_analyzer.reply_baseline_p90(db, clock(), cfg.settings.scoring)
    ha = trend_analyzer.compute_thread_hype(db, a, clock(), cfg.settings.scoring, p90)
    hb = trend_analyzer.compute_thread_hype(db, b, clock(), cfg.settings.scoring, p90)
    assert ha.score < 15, "historische Summen dürfen keinen Hype erzeugen"
    assert hb.score >= 75 and hb.basis == "measured_growth"
    assert 70 <= hb.details["replies_per_hour"] <= 90


def test_hype_without_window_is_flagged_as_estimate(cfg, db):
    clock = Clock()
    _mk_item(db, clock, "n", replies=10, new_thread=True)
    db.add_snapshot("n", clock(), 10, None, "h")
    h = trend_analyzer.compute_thread_hype(db, db.get_item("n"), clock(), cfg.settings.scoring, 3.0)
    assert h.basis == "signals_only" and "Schätzung" in h.explanation or "Signalen" in h.explanation


def test_hype_cross_source_and_competitor_bonus(cfg, db):
    clock = Clock()
    _mk_item(db, clock, "x", replies=0)
    row = db.get_item("x")
    base = trend_analyzer.compute_thread_hype(db, row, clock(), cfg.settings.scoring, 3.0)
    more = trend_analyzer.compute_thread_hype(db, row, clock(), cfg.settings.scoring, 3.0, related_families=2, competitor_hit=True)
    assert more.score >= base.score + 20 and more.details["competitor_covered"]


def test_video_hype_vs_channel_baseline(cfg, db):
    clock = Clock()
    for i in range(4):   # Historie des Kanals: ~5000 Aufrufe
        db.insert_item(id=f"v{i}", source_id="yt", source_name="Y", family="youtube", kind="video", url="u", canonical_url="u",
                       external_id=f"v{i}", title="alt", published_at=(clock() - timedelta(days=10 + i)).isoformat(),
                       first_seen_at=clock().isoformat(), last_seen_at=clock().isoformat(), last_updated_at=clock().isoformat(),
                       content_hash=f"h{i}", view_count=5000)
    db.insert_item(id="new", source_id="yt", source_name="Y", family="youtube", kind="video", url="u", canonical_url="u",
                   external_id="new", title="neu", published_at=(clock() - timedelta(hours=10)).isoformat(),
                   first_seen_at=clock().isoformat(), last_seen_at=clock().isoformat(), last_updated_at=clock().isoformat(),
                   content_hash="hn", view_count=20000)
    med = trend_analyzer.channel_median_views(db, "yt", "new", clock())
    assert med == 5000
    h = trend_analyzer.compute_video_hype(db, db.get_item("new"), clock(), med)
    assert h.basis == "channel_baseline" and h.score >= 70


# ------------------------------------------------------------------ Dedup / Ideen
def test_dedup_and_cross_source(cfg, db):
    clock = Clock()
    assert item_id("ff", "73673") == item_id("ff", "73673") != item_id("ff", "73674")
    assert content_hash("A", "text") == content_hash("a", "TEXT") != content_hash("A", "anderer")
    sw = cfg.keywords.stopwords
    t1 = topic_tokens("Lidl Feuerwerk Prospekt 2026/27 online", sw)
    t2 = topic_tokens("Lidl Prospekt 2026 alle Neuheiten (Video)", sw)
    assert jaccard(t1, t2) >= 0.3
    db.insert_item(id="yt1", source_id="y", source_name="Y", family="youtube", url="u", canonical_url="u", external_id="1",
                   title="Lidl Prospekt 2026 alle Neuheiten (Video)", first_seen_at=clock().isoformat(), last_seen_at=clock().isoformat(),
                   last_updated_at=clock().isoformat(), content_hash="h", topic_key=topic_key(t2), categories='["COMPETITOR_CONTENT"]')
    rel = find_related(db, "other", "feuerwerk-forum", t1, clock())
    assert rel["families"] == {"youtube"} and rel["competitor_hit"]
    assert find_related(db, "other", "youtube", t1, clock())["families"] == set()      # gleiche Familie zählt nicht


def test_content_ideas_are_factual(cfg):
    opp, titles, urgent = fallback_ideas("Funke Neuheiten", ["NEW_FIREWORKS_RELEASE"], ["Funke"], [], True, Clock()())
    assert urgent and titles and "Konkurrenz" in opp
    assert not any(w in " ".join(titles).lower() for w in ("krass", "unglaublich", "schock", "!!!"))
