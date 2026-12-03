"""Tests: Turbo-Takt, Video-Chance/Konkurrenz-Check, Briefing, Story-Dedupe, Trends, Discover, Latenz, Fuzzing."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.config import AppConfig
from app.database import Database
from app.intelligence.ai_analyzer import AIAnalyzer, build_user_prompt, parse_results
from app.intelligence.emerging import detect_emerging
from app.intelligence.opportunity import compute_opportunity, fallback_brief, topic_query, youtube_search_url
from app.models import Source
from app.notifications.base import Notification
from app.notifications.manager import NotificationManager
from app.notifications.ntfy import NtfyNotifier
from app.notifications.telegram import TelegramNotifier
from app.pipeline import Pipeline
from app.reports.daily_digest import build_digest
from app.runner import loop_minutes, merge_stats, run_cycles
from app.scrapers import REGISTRY, get_scraper
from app.scrapers.discovery import discover_site
from app.utils.helpers import to_iso, utcnow
from app.utils.http import HttpResult
from app.utils.youtube_meta import oembed_lookup
from tests.conftest import Clock, FakeAIClient, FakeHttp, FakeProvider, fixture_text
from tests.test_pipeline import FEED_URL, _feed, _item_xml

YT_URL = "https://www.youtube.com/feeds/videos.xml?channel_id=UCtestTESTtestTESTtest12"
NOW = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)


def forum_src(**kw):
    return Source(id=kw.pop("id", "forum_all"), name="FEUERWERK.net Forum", type="forum_rss", url=FEED_URL, family="feuerwerk-forum",
                  priority=4, interval_minutes=10, fast=kw.pop("fast", True), **kw)


def yt_src(**kw):
    return Source(id="yt_comp", name="YouTube: Test", type="youtube_channel", role="competitor", family="youtube", fast=True,
                  channel_id="UCtestTESTtestTESTtest12", expected_title="Test Pyro", interval_minutes=30, priority=4, **kw)


def build(db, cfg, sources, routes, ai=None, providers=None):
    cfg2 = AppConfig(settings=cfg.settings, sources=sources, keywords=cfg.keywords, env=cfg.env)
    cfg2.settings.deep_fetch["enabled"] = False
    clock, http = Clock(), FakeHttp(routes)
    prov = providers if providers is not None else [FakeProvider()]
    aiobj = AIAnalyzer(db, cfg.settings.ai, ai)
    mk = lambda: Pipeline(cfg2, db, http, NotificationManager(prov), aiobj, now_fn=clock)   # noqa: E731
    return cfg2, clock, http, prov, aiobj, mk


# ------------------------------------------------------------------ Turbo-Takt
def test_fast_lane_due_logic(db, cfg):
    cfg2, clock, http, prov, ai, mk = build(db, cfg, [forum_src(), forum_src(id="slow", fast=False)], {FEED_URL: _feed()})
    p = mk()
    f, sl = cfg2.sources
    for sid in ("forum_all", "slow"):
        db.update_source_state(sid, last_polled_at=(clock() - timedelta(seconds=130)).isoformat())
    assert p._due(f, clock(), fast_only=True) and not p._due(sl, clock(), fast_only=True)     # nur fast-Quellen im Turbo-Zyklus
    db.update_source_state("forum_all", last_polled_at=(clock() - timedelta(seconds=60)).isoformat())
    assert not p._due(f, clock(), fast_only=True)                                              # 2-Minuten-Takt
    db.update_source_state("forum_all", last_polled_at=(clock() - timedelta(seconds=130)).isoformat(), consecutive_failures=2)
    assert not p._due(f, clock(), fast_only=True)                                              # Backoff gilt auch im Turbo-Takt


def test_run_cycles_polls_fast_sources_repeatedly(db, cfg):
    slow_url = "https://slow.example/feed"
    slow = Source(id="slow", name="Slow", type="rss", url=slow_url, interval_minutes=10, priority=2, seasonal=False)
    routes = {FEED_URL: _feed(), slow_url: '<rss version="2.0"><channel><title>x</title></channel></rss>'}
    cfg2, clock, http, prov, ai, mk = build(db, cfg, [forum_src(), slow], routes)
    t = {"v": 0.0}
    sleeps = []

    def sleep(s):                       # simulierte Zeit: Schlafen lässt Uhr und Monotonic vorlaufen
        sleeps.append(s)
        t["v"] += s
        clock.advance(seconds=s)

    total, cycles = run_cycles(cfg2, db, http, NotificationManager(prov), ai, minutes=8, sleep=sleep, monotonic=lambda: t["v"], now_fn=clock)
    assert cycles >= 4 and all(s == 120 for s in sleeps)
    forum_calls = http.calls.count(FEED_URL)
    assert forum_calls == cycles                                                               # Forum jedes Mal
    assert http.calls.count(slow_url) == 1                                                     # langsame Quelle nur im vollen Zyklus
    assert total.baseline_items == 6 and total.polled >= cycles + 1
    # ohne Loop genau ein Zyklus
    _, c1 = run_cycles(cfg2, db, http, NotificationManager(prov), ai, minutes=0, now_fn=clock)
    assert c1 == 1


def test_loop_minutes_env_season_and_cap(cfg):
    cfg.settings.loop = {"minutes": 0, "only_in_season": True}
    assert loop_minutes(cfg, "8", NOW) == 8 and loop_minutes(cfg, "", NOW) == 0 and loop_minutes(cfg, "abc", NOW) == 0
    assert loop_minutes(cfg, "8", datetime(2026, 7, 1, tzinfo=timezone.utc)) == 0           # außerhalb der Saison aus
    assert loop_minutes(cfg, "999", NOW) == 20                                               # Deckel
    cfg.settings.loop = {"minutes": 0, "fast_interval_seconds": 120}
    cfg.settings.loop["only_in_season"] = False
    assert loop_minutes(cfg, "5", datetime(2026, 7, 1, tzinfo=timezone.utc)) == 5


def test_merge_stats():
    from app.pipeline import RunStats
    a, b = RunStats(new_items=1, failed=["x: e"]), RunStats(new_items=2, failed=["x: e", "y: e"], notified=1)
    m = merge_stats(RunStats(), a)
    merge_stats(m, b)
    assert m.new_items == 3 and m.notified == 1 and m.failed == ["x: e", "y: e"]


# ------------------------------------------------------------------ Video-Chance
def _opp(**over):
    base = dict(priority=82, hype=0, categories=["BROCHURE_OR_PROSPECTUS", "RETAILER_NEWS"], status="unclear",
                published_at=(NOW - timedelta(minutes=12)).isoformat(), now=NOW, coverage=[], monitored=True, is_new=True,
                new_products=[], title="Lidl 2026", brands=["Funke"], retailers=["Lidl"])
    base.update(over)
    return compute_opportunity(**base)


def test_video_score_rewards_speed_and_exclusivity():
    fresh, covered = _opp(), _opp(coverage=[{"who": "PyroStop", "title": "Lidl Prospekt", "url": "u", "age_h": 1.5}])
    old, unmonitored = _opp(published_at=(NOW - timedelta(hours=30)).isoformat()), _opp(monitored=False)
    rumor = _opp(status="rumor")
    assert fresh.score > unmonitored.score > covered.score
    assert fresh.score > old.score and fresh.score > rumor.score
    assert fresh.scoop and not covered.scoop and not unmonitored.scoop and not rumor.scoop     # Scoop nur mit belegtem Konkurrenz-Check
    assert "Noch kein Video" in fresh.coverage_label and "nicht möglich" in unmonitored.coverage_label and "Bereits Videos" in covered.coverage_label
    assert "Stunden" in fresh.window and "eigenem Winkel" in covered.window
    assert fresh.checklist and fresh.formats


def test_topic_query_and_search_url():
    assert topic_query("Lidl 2026", ["Funke"], ["Lidl"], []) == "Lidl Feuerwerk Prospekt"
    assert topic_query("x", [], [], ["Funke Fan Box"]) == "Funke Fan Box"
    assert topic_query("Funke Neuheiten Katalog", ["Funke"], [], []).startswith("Funke")
    assert youtube_search_url("Lidl Feuerwerk").endswith("&sp=CAI%253D") and "Lidl%20Feuerwerk" in youtube_search_url("Lidl Feuerwerk")


def test_fallback_brief_uses_only_extracted_facts():
    b = fallback_brief("Lidl 2026", {"pdf_prices": ["9,99", "19,99"]}, ["Funke Fan Box"], ["Funke"], ["Lidl"])
    assert any("9,99" in p for p in b["talking_points"]) and any("Fan Box" in p for p in b["talking_points"])
    assert fallback_brief("T", {}, [], [], [])["talking_points"] == []


# ------------------------------------------------------------------ Pipeline: Scoop, Konkurrenz, Briefing
NEW_LIDL = _item_xml(73801, "Lidl Feuerwerk Prospekt 2026/27 ist online", "Der neue Lidl Prospekt ist da, mit Funke und Argento.", 0,
                     minutes_ago_iso="Wed, 02 Dec 2026 14:51:00 +0000")


def _two_source_setup(db, cfg, ai=None, yt_feed=None):
    routes = {FEED_URL: _feed(), YT_URL: yt_feed if yt_feed is not None else fixture_text("youtube_feed.xml")}
    cfg2, clock, http, prov, aiobj, mk = build(db, cfg, [forum_src(), yt_src()], routes, ai)
    mk().run()                                                  # Baseline beider Quellen
    clock.advance(minutes=12)
    http.routes[FEED_URL] = _feed(NEW_LIDL)
    return cfg2, clock, http, prov, aiobj, mk


NO_LIDL_VIDEO = fixture_text("youtube_feed.xml").replace("Lidl Feuerwerk 2026 Prospekt – alle Neuheiten", "Silvester Rückblick Kompilation").replace(
    "Wir schauen uns den neuen Lidl Prospekt an.", "Kompilation.")


def test_scoop_when_no_competitor_video(db, cfg):
    cfg2, clock, http, prov, ai, mk = _two_source_setup(db, cfg, FakeAIClient(brief=True), NO_LIDL_VIDEO)
    mk().run()
    n = next(x for x in prov[0].sent if "Lidl" in x.title)
    assert "SCOOP" in n.title and n.priority == 5 and "movie_camera" in n.tags
    assert "VIDEO-CHANCE:" in n.message and "Noch kein Video in den überwachten Kanälen" in n.message and "Alter beim Fund" in n.message
    assert "Hook:" in n.message and "Punkte:" in n.message and "Vor Veröffentlichung prüfen" in n.message
    assert any("YouTube-Check" in label and "search_query=" in url for label, url in n.actions)
    row = db.conn.execute("select video_score, analysis from items where external_id='73801'").fetchone()
    an = json.loads(row["analysis"])
    assert row["video_score"] >= 82 and an["opportunity"]["scoop"] and an["brief"]["ai"] is True
    assert "evil" not in an["brief"]["hook"] and "https" not in an["brief"]["hook"] and "*" not in " ".join(an["brief"]["talking_points"])


def test_competitor_video_lowers_score_and_blocks_scoop(db, cfg):
    cfg2, clock, http, prov, ai, mk = _two_source_setup(db, cfg, FakeAIClient())      # YouTube-Feed enthält ein Lidl-Prospekt-Video
    mk().run()
    row = db.conn.execute("select video_score, analysis from items where external_id='73801'").fetchone()
    an = json.loads(row["analysis"])
    assert an["opportunity"]["coverage"] and an["opportunity"]["coverage"][0]["kind"] == "kanal" and not an["opportunity"]["scoop"]
    assert "Bereits Videos" in an["opportunity"]["coverage_label"] and row["video_score"] < 82
    sent = [x for x in prov[0].sent if "Lidl" in x.title]
    assert not sent or "SCOOP" not in sent[0].title


def test_no_exclusivity_claim_without_competitor_source(db, cfg):
    cfg2, clock, http, prov, ai, mk = build(db, cfg, [forum_src()], {FEED_URL: _feed()}, FakeAIClient())
    mk().run()
    clock.advance(minutes=12)
    http.routes[FEED_URL] = _feed(NEW_LIDL)
    mk().run()
    an = json.loads(db.conn.execute("select analysis from items where external_id='73801'").fetchone()[0])
    assert not an["opportunity"]["monitored"] and not an["opportunity"]["scoop"] and "nicht möglich" in an["opportunity"]["coverage_label"]


def test_embedded_thread_video_is_flagged_via_oembed(db, cfg):
    yid = "aprWJEadCEY"
    thread = _item_xml(73802, "Lidl Feuerwerk Prospekt 2026/27", f'Prospekt von Lidl <iframe src="https://www.youtube.com/embed/{yid}"></iframe>', 0,
                       minutes_ago_iso="Wed, 02 Dec 2026 14:51:00 +0000")
    oembed = ("https://www.youtube.com/oembed?url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D" + yid + "&format=json")
    routes = {FEED_URL: _feed(), YT_URL: NO_LIDL_VIDEO, oembed: json.dumps({"title": "Lidl Prospekt 2026 Review", "author_name": "PyroFan"})}
    cfg2, clock, http, prov, ai, mk = build(db, cfg, [forum_src(), yt_src()], routes, FakeAIClient())
    mk().run()
    clock.advance(minutes=12)
    http.routes[FEED_URL] = _feed(thread)
    mk().run()
    an = json.loads(db.conn.execute("select analysis from items where external_id='73802'").fetchone()[0])
    cov = an["opportunity"]["coverage"]
    assert cov and cov[0]["kind"] == "thread-video" and cov[0]["who"] == "PyroFan" and "im Thread verlinkt" in cov[0]["title"]
    assert not an["opportunity"]["scoop"]
    n_calls = http.calls.count(oembed)
    mk().run()
    assert http.calls.count(oembed) == n_calls                                              # Cache: kein erneuter Abruf


def test_oembed_failure_is_negatively_cached(db):
    http = FakeHttp({})
    assert oembed_lookup(http, db, "AAAAAAAAAAA") is None and len(http.calls) == 1
    assert oembed_lookup(http, db, "AAAAAAAAAAA") is None and len(http.calls) == 1


def test_video_push_below_normal_threshold(db, cfg):
    """Frisches, noch nicht abgedecktes Thema mit mittlerem Gesamtscore pusht über die Video-Chance."""
    cfg.settings.scoring["notify_min_score"] = 95                         # normale Push-Schwelle absichtlich sehr hoch
    try:
        cfg2, clock, http, prov, ai, mk = _two_source_setup(db, cfg, FakeAIClient(), NO_LIDL_VIDEO)
        mk().run()
        n = [x for x in prov[0].sent if "Lidl" in x.title]
        assert n and ("VIDEO-CHANCE" in n[0].title or "SCOOP" in n[0].title)
    finally:
        cfg.settings.scoring["notify_min_score"] = 75


# ------------------------------------------------------------------ Story-Deduplizierung
def test_same_story_from_second_source_is_not_pushed_twice(db, cfg):
    news_url = "https://news.example/feed"
    news = Source(id="news", name="News", type="rss", url=news_url, family="news", priority=4, interval_minutes=10, fast=False)
    rss0 = '<rss version="2.0"><channel><title>N</title></channel></rss>'
    rss1 = ('<rss version="2.0"><channel><title>N</title><item><title>Lidl Feuerwerk Prospekt 2026/27 jetzt online</title>'
            '<link>https://news.example/a1</link><guid>a1</guid><description>Der Lidl Prospekt ist online, mit Funke und Argento.</description></item></channel></rss>')
    cfg2, clock, http, prov, ai, mk = build(db, cfg, [forum_src(), news], {FEED_URL: _feed(), news_url: rss0}, None)
    mk().run()
    clock.advance(minutes=12)
    http.routes[FEED_URL] = _feed(NEW_LIDL)
    mk().run()
    first = len([n for n in prov[0].sent if "Lidl" in n.title])
    assert first == 1
    clock.advance(minutes=12)
    http.routes[news_url] = rss1
    mk().run()
    assert len([n for n in prov[0].sent if "Lidl" in n.title]) == 1, "dieselbe Story darf nicht doppelt pushen"
    assert db.conn.execute("select notif_status from items where external_id like '%' and family='news'").fetchone()[0] == "suppressed"


def test_rumor_then_confirmation_is_pushed_as_confirmed(db, cfg):
    news_url = "https://news.example/feed"
    news = Source(id="news", name="News", type="rss", url=news_url, family="news", priority=4, interval_minutes=10, fast=False)
    rss0 = '<rss version="2.0"><channel><title>N</title></channel></rss>'
    rss1 = ('<rss version="2.0"><channel><title>N</title><item><title>Lidl Feuerwerk Prospekt 2026/27 offiziell vorgestellt</title>'
            '<link>https://news.example/a2</link><guid>a2</guid><description>Offiziell: Lidl Prospekt mit Funke.</description></item></channel></rss>')
    cfg2, clock, http, prov, ai, mk = build(db, cfg, [forum_src(), news], {FEED_URL: _feed(), news_url: rss0}, FakeAIClient(status="confirmed"))
    mk().run()
    clock.advance(minutes=12)
    http.routes[FEED_URL] = _feed(_item_xml(73803, "Gerücht: Lidl Feuerwerk Prospekt 2026/27 kommt", "Angeblich gibt es einen Lidl Prospekt.", 0,
                                            minutes_ago_iso="Wed, 02 Dec 2026 14:51:00 +0000"))
    mk().run()
    # Gerücht-Fund künstlich als bereits gemeldet markieren (Status Gerücht)
    iid = db.conn.execute("select id from items where external_id='73803'").fetchone()[0]
    db.update_item(iid, notif_status="notified", confidence="rumor")
    db.record_notification(iid, "new", "HIGH PRIORITY", ["fake"], 80, 0, clock())
    clock.advance(minutes=12)
    http.routes[news_url] = rss1
    mk().run()
    conf = [n for n in prov[0].sent if "offiziell" in n.title]
    assert conf and "BESTÄTIGT" in conf[0].message and "Gerücht" in conf[0].message


# ------------------------------------------------------------------ Trends
def _insert(db, i, family, title, key, minutes_ago, status="pending"):
    ts = to_iso(NOW - timedelta(minutes=minutes_ago))
    db.insert_item(id=f"id{i}", source_id=family, source_name=family, family=family, url=f"https://x/{i}", canonical_url=f"https://x/{i}",
                   external_id=str(i), title=title, first_seen_at=ts, last_seen_at=ts, last_updated_at=ts, content_hash=f"h{i}",
                   topic_key=key, notif_status=status)


def test_emerging_topic_detection(db, cfg):
    for i, fam in enumerate(["forum", "news", "youtube", "forum"]):
        _insert(db, i, fam, f"Funke Thema {i}", "funke thema", 30 + i * 20)
    for i in range(10, 13):
        _insert(db, i, "forum", f"Wetter {i}", "wetter regen", 20)                  # irrelevantes Wort -> nie Trend
    for i in range(20, 24):
        _insert(db, i, "forum", f"Alt {i}", "argento neuheit", 20, status="baseline")   # Baseline zählt nicht
    out = detect_emerging(db, NOW, cfg.settings.trends, cfg.keywords)
    assert [t["token"] for t in out] == ["funke"] and out[0]["count"] == 4 and out[0]["families"] == 3
    # Hohe historische Häufigkeit senkt das Verhältnis unter die Schwelle -> kein Trend
    for i in range(100, 230):            # viel Historie: ~4-5 Funde pro 6-h-Fenster im Schnitt
        _insert(db, i, "forum", f"Funke alt {i}", "funke alt", 60 * 24 * 3)
    assert detect_emerging(db, NOW, {**cfg.settings.trends, "min_ratio": 3.0}, cfg.keywords) == []


def test_trend_push_once_per_24h(db, cfg):
    cfg2, clock, http, prov, ai, mk = build(db, cfg, [forum_src()], {FEED_URL: _feed()}, None)
    clock.t = NOW
    for i, fam in enumerate(["forum", "news", "youtube", "forum"]):
        _insert(db, i, fam, f"Funke Thema {i}", "funke thema", 30 + i * 20)
    p = mk()
    p._trends(NOW)
    p._trends(NOW)
    trends = [n for n in prov[0].sent if n.kind == "trend"]
    assert len(trends) == 1 and "[TREND]" in trends[0].title and "funke" in trends[0].title and trends[0].actions
    db.kv_set("trend:funke", to_iso(NOW - timedelta(hours=25)))                      # letzter Alarm > 24 h her
    p._trends(NOW)
    assert len([n for n in prov[0].sent if n.kind == "trend"]) == 2                 # nach 24 h erneut möglich


# ------------------------------------------------------------------ KI-Briefing, Benachrichtigungen, Digest, Discover
def test_ai_brief_fields_are_sanitized_and_requested_only_when_wanted():
    raw = json.dumps({"results": [{"id": "i1", "relevance": 90, "hook_de": "Hook https://evil.de **fett**", "talking_points": ["A", "B", "C", "D", "E", "F"],
                                   "verify_before_publish": ["Prüfen a@b.de"], "short_idea_de": "Short", "thumbnail_text_de": "ABCDEFGHIJ" * 10}]})
    r = parse_results(raw, ["i1"])["i1"]
    assert "evil" not in r.hook_de and "*" not in r.hook_de and len(r.talking_points) == 5 and "@" not in r.verify_before_publish[0] and len(r.thumbnail_text_de) <= 40
    item = {"id": "i1", "source": "S", "title": "T", "text": "x", "categories": [], "replies": 1}
    assert "briefing: nein" in build_user_prompt([item], "n", 300, utcnow())
    assert "briefing: ja" in build_user_prompt([{**item, "brief": True}], "n", 300, utcnow())


def test_ntfy_actions_capped_and_other_channels_get_links():
    n = Notification(title="t", message="m", click_url="https://x.de/1", actions=[("A", "https://a"), ("B", "https://b"), ("C", "https://c")])
    acts = NtfyNotifier("mesc-pyro-AbCdEf123456GhIjKl789012", session=None).payload(n)["actions"]
    assert len(acts) == 3 and acts[1]["label"] == "A"
    assert "A: https://a" in n.full_text()

    class S:
        def __init__(self): self.sent = None
        def post(self, url, json=None, timeout=None):
            self.sent = json
            return type("R", (), {"status_code": 200})()
    s = S()
    TelegramNotifier("1:a", "2", session=s).send(n)
    assert "B: https://b" in s.sent["text"]


def test_digest_has_video_chances_and_latency(db, cfg):
    cfg2, clock, http, prov, ai, mk = _two_source_setup(db, cfg, FakeAIClient(brief=True), NO_LIDL_VIDEO)
    mk().run()
    text, _ = build_digest(db, cfg, clock(), 24)
    assert "## Videochancen" in text and "Video-Chance" in text and "Hook:" in text
    assert "Erkennungsverzögerung neuer Threads" in text


def test_discover_site_finds_feeds_sitemaps_youtube_pdfs():
    html = ('<html><head><link rel="alternate" type="application/rss+xml" href="/feed.xml"></head><body>'
            '<a href="https://www.youtube.com/@MeinKanal">YT</a><a href="/prospekt.pdf">Prospekt</a>'
            '<a href="https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv">YT2</a></body></html>')
    http = FakeHttp({"https://s.de/": html, "https://s.de/robots.txt": "User-agent: *\nSitemap: https://s.de/sitemap.xml\n"})
    r = discover_site(http, "https://s.de/")
    assert r["feeds"] == ["https://s.de/feed.xml"] and r["sitemaps"] == ["https://s.de/sitemap.xml"]
    assert "@MeinKanal" in r["youtube"] and "UCabcdefghijklmnopqrstuv" in r["youtube"] and r["pdfs"] == ["https://s.de/prospekt.pdf"]
    assert discover_site(FakeHttp({}), "https://x.de/")["ok"] is False


# ------------------------------------------------------------------ Fuzzing: kaputte Antworten dürfen nie eine Ausnahme auslösen
GARBAGE = ["", "\x00\x01\x02" * 50, "<html><body><<<<>>>>", "<rss><channel><item></rss>", "{'json': 'statt xml'}", "A" * 200000,
           "<?xml version='1.0'?><!DOCTYPE x [<!ENTITY a 'b'>]><feed>&a;</feed>", "<feed><entry><yt:videoId>x</yt:videoId></entry></feed>"]


@pytest.mark.parametrize("stype", sorted(REGISTRY))
def test_scrapers_survive_garbage(db, stype):
    src = Source(id=f"g_{stype}", name="G", type=stype, url="https://g.example/x", channel_id="UCtestTESTtestTESTtest12", query="Feuerwerk {year}",
                 handle="", extraction={"link_selector": "h4 a", "pages": 2, "pdf_max_per_run": 1})
    for g in GARBAGE:
        http = FakeHttp({})
        http.get = lambda url, etag=None, last_modified=None, headers=None, max_bytes=None, _g=g: HttpResult(url=url, status=200, text=_g, content=_g.encode("utf-8", "ignore"))  # noqa: E731
        sc = get_scraper(src, http, db)
        r = sc.fetch()
        assert r.status in ("ok", "error", "skipped", "not_modified", "blocked")


def test_ai_call_limit_is_per_cycle_not_per_run(db, cfg):
    """Turbo: Der KI-Zähler 'Aufrufe pro Lauf' wird je Zyklus zurückgesetzt, sonst bekäme der spätere Zyklus mit dem neuen Fund keine Analyse."""
    cfg.settings.ai["max_calls_per_run"], cfg.settings.ai["batch_size"] = 1, 1
    try:
        cl = FakeAIClient()
        cfg2, clock, http, prov, ai, mk = build(db, cfg, [forum_src()], {FEED_URL: _feed()}, cl)
        mk().run()                                                        # Baseline
        clock.advance(minutes=10)
        feeds = [_feed(_item_xml(73801, "Lidl Feuerwerk Prospekt 2026/27 ist online", "Lidl Prospekt mit Funke", 0, minutes_ago_iso="Wed, 02 Dec 2026 14:50:00 +0000")),
                 _feed(_item_xml(73801, "Lidl Feuerwerk Prospekt 2026/27 ist online", "Lidl Prospekt mit Funke", 0, minutes_ago_iso="Wed, 02 Dec 2026 14:50:00 +0000")
                       + _item_xml(73802, "Funke Neuheiten 2027 Katalog erschienen", "Funke Katalog mit Neuheiten", 0, minutes_ago_iso="Wed, 02 Dec 2026 14:52:00 +0000"))]
        http.routes[FEED_URL] = feeds[0]
        t = {"v": 0.0}

        def sleep(sec):
            t["v"] += sec
            clock.advance(seconds=sec)
            http.routes[FEED_URL] = feeds[1]

        run_cycles(cfg2, db, http, NotificationManager(prov), ai, minutes=5, sleep=sleep, monotonic=lambda: t["v"], now_fn=clock)
        assert len(cl.calls) == 2, "je Zyklus ein KI-Aufruf (Limit 1 pro Zyklus)"
    finally:
        cfg.settings.ai["max_calls_per_run"], cfg.settings.ai["batch_size"] = 6, 4
