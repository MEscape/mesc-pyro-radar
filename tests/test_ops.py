"""Praxis-Fixes: YouTube-API statt gesperrtem RSS, GDELT, 403-Eskalation, robots-Pause, Lauf-Protokoll/Watchdog, Selbst-Neustart-Kette."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests
import yaml

from app.config import AppConfig
from app.models import Source
from app.notifications.manager import NotificationManager
from app.pipeline import Pipeline
from app.scrapers.gdelt import GdeltScraper, build_gdelt_url, parse_gdelt
from app.scrapers.youtube import YouTubeScraper
from app.scrapers.youtube_api import YouTubeApi, YouTubeApiError, YouTubeQuotaExceeded
from app.utils.health import ping
from app.utils.helpers import to_iso, utcnow
from app.utils.http import HttpClient, HttpResult
from app.utils.logging import redact
from tests.conftest import Clock, FakeHttp, FakeProvider, fixture_text
from tests.test_pipeline import FEED_URL, _feed

ROOT = Path(__file__).resolve().parent.parent
CID = "UCtestTESTtestTESTtest12"
SECRET_KEY = "AIzaSyDUMMY-secret-key-1234567890"


class Resp:
    def __init__(self, code=200, body=None):
        self.status_code, self._b = code, body

    def json(self):
        if self._b is None:
            raise ValueError("kein json")
        return self._b


class FakeYT:
    """Fake für requests.Session: antwortet je API-Pfad."""

    def __init__(self, routes=None, exc=None):
        self.routes, self.exc, self.calls = routes or {}, exc, []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        if self.exc:
            raise self.exc
        path = url.rsplit("/", 1)[-1]
        r = self.routes.get(path)
        return r(params) if callable(r) else (r if r is not None else Resp(404, {}))


PLAYLIST = Resp(200, {"items": [
    {"snippet": {"title": "Lidl Feuerwerk 2026 Prospekt", "description": "Der neue Prospekt", "publishedAt": "2026-12-02T10:00:00Z",
                 "videoOwnerChannelTitle": "Test Pyro Kanal", "resourceId": {"videoId": "AAAAAAAAAAA"}},
     "contentDetails": {"videoId": "AAAAAAAAAAA", "videoPublishedAt": "2026-12-02T09:55:00Z"}},
    {"snippet": {"title": "Private video", "resourceId": {"videoId": "BBBBBBBBBBB"}}, "contentDetails": {"videoId": "BBBBBBBBBBB"}}]})
VIDEOS = Resp(200, {"items": [{"id": "AAAAAAAAAAA", "statistics": {"viewCount": "15000", "likeCount": "900", "commentCount": "40"}}]})


def api_for(db, **kw):
    return YouTubeApi(SECRET_KEY, db, session=FakeYT({"playlistItems": PLAYLIST, "videos": VIDEOS, **kw.pop("routes", {})}), **kw)


# ------------------------------------------------------------------ YouTube API
def test_api_scraper_returns_videos_with_stats_and_checks_title(db):
    api = api_for(db)
    src = Source(id="y", name="Y", type="youtube_channel", role="competitor", channel_id=CID, expected_title="Test Pyro")
    sc = YouTubeScraper(src, FakeHttp(), db)
    sc.api = api
    r = sc.fetch()
    assert r.status == "ok" and len(r.items) == 1                      # "Private video" wird übersprungen
    v = r.items[0]
    assert v.view_count == 15000 and v.extra["ratings"] == 900 and v.extra["via"] == "api" and v.published_at.hour == 9
    assert api.units_today() == 2                                        # playlistItems(1) + videos(1)
    assert api.session.calls[0][1]["playlistId"] == "UU" + CID[2:]
    bad = Source(id="y2", name="Y", type="youtube_channel", channel_id=CID, expected_title="Pyro Phoenix")
    sc2 = YouTubeScraper(bad, FakeHttp(), db)
    sc2.api = api
    r2 = sc2.fetch()
    assert r2.status == "error" and "passt nicht" in r2.error            # Titel-Schutz gilt auch über die API


def test_api_handle_resolution_and_channel_search(db):
    ch = {"items": [{"id": CID, "snippet": {"title": "Test Pyro Kanal", "customUrl": "@testpyro"}, "statistics": {"subscriberCount": "12345", "videoCount": "321"}}]}
    api = api_for(db, routes={"channels": Resp(200, ch), "search": Resp(200, {"items": [{"id": {"channelId": CID}}]})})
    c = api.channel_by_handle("testpyro")
    assert c["id"] == CID and c["subscribers"] == 12345 and api.session.calls[0][1]["forHandle"] == "@testpyro"
    cands = api.search_channels("Test Pyro")
    assert cands[0]["title"] == "Test Pyro Kanal" and api.units_today() == 1 + 100 + 1        # Kanalsuche kostet 100
    src = Source(id="yh", name="Y", type="youtube_channel", handle="testpyro", expected_title="Test Pyro")
    sc = YouTubeScraper(src, FakeHttp(), db)
    sc.api = api
    assert sc.fetch().status == "ok"
    assert db.conn.execute("select channel_id from resolved_channels where source_id='yh'").fetchone()[0] == CID


def test_api_errors_never_leak_the_key_and_quota_is_enforced(db):
    resp403 = Resp(403, {"error": {"errors": [{"reason": "accessNotConfigured"}]}})
    with pytest.raises(YouTubeApiError) as e:
        api_for(db, routes={"playlistItems": resp403}).uploads(CID)
    assert SECRET_KEY not in str(e.value) and "nicht aktiviert" in str(e.value)
    with pytest.raises(YouTubeApiError) as e2:
        YouTubeApi(SECRET_KEY, db, session=FakeYT(exc=requests.ConnectionError(f"https://x?key={SECRET_KEY}"))).uploads(CID)
    assert SECRET_KEY not in str(e2.value)
    with pytest.raises(YouTubeApiError):
        api_for(db).uploads("kein-gueltiger-id")
    # Tageskontingent von Google erreicht -> API bis morgen gesperrt (kein Dauerbeschuss)
    quota = Resp(403, {"error": {"errors": [{"reason": "quotaExceeded"}]}})
    a = api_for(db, routes={"playlistItems": quota})
    with pytest.raises(YouTubeQuotaExceeded):
        a.uploads(CID)
    assert not a.available()
    # lokales Budget
    b = YouTubeApi(SECRET_KEY, db, session=FakeYT({"playlistItems": PLAYLIST}), daily_units=0)
    with pytest.raises(YouTubeQuotaExceeded):
        b.uploads(CID)


def test_quota_exhausted_falls_back_to_rss_and_robots_message_points_to_api_key(db):
    api = api_for(db, routes={"playlistItems": Resp(403, {"error": {"errors": [{"reason": "quotaExceeded"}]}})})
    src = Source(id="y", name="Y", type="youtube_channel", channel_id=CID, expected_title="Test Pyro")
    rss = "https://www.youtube.com/feeds/videos.xml?channel_id=" + CID
    sc = YouTubeScraper(src, FakeHttp({rss: fixture_text("youtube_feed.xml")}), db)
    sc.api = api
    assert sc.fetch().status == "ok"                                      # Rückfall auf RSS, solange robots.txt es erlaubt
    blocked = FakeHttp({rss: HttpResult(url=rss, robots_disallowed=True, error="robots.txt disallows")})
    sc2 = YouTubeScraper(src, blocked, db)                                # ohne API-Key + robots-Sperre (Praxisfall)
    r = sc2.fetch()
    assert r.status == "skipped" and "YOUTUBE_API_KEY" in r.error


# ------------------------------------------------------------------ GDELT
GD = json.dumps({"articles": [{"url": "https://www.news.de/a?utm_source=x", "title": "Lidl Feuerwerk Prospekt 2026 ist da", "seendate": "20261203T101500Z",
                               "domain": "news.de", "language": "German"}, {"url": "", "title": "ohne url"}]})


def test_gdelt_url_parse_and_scraper(db):
    now = datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc)
    u = build_gdelt_url("Feuerwerk {next_year} sourcelang:german", "1d", 10, now)
    assert u.startswith("https://api.gdeltproject.org/api/v2/doc/doc?query=Feuerwerk+2028") and "mode=artlist" in u and "maxrecords=10" in u   # Berliner Jahr
    items = parse_gdelt(GD, "g")
    assert len(items) == 1 and items[0].url == "https://www.news.de/a" and items[0].published_at.hour == 10 and items[0].extra["via"] == "gdelt"
    src = Source(id="g", name="G", type="gdelt", query="Feuerwerk sourcelang:german")
    url = build_gdelt_url(src.query)
    assert GdeltScraper(src, FakeHttp({url: GD}), db).fetch().items[0].title.startswith("Lidl")
    assert GdeltScraper(src, FakeHttp({url: ""}), db).fetch().items == []                    # leer = keine Treffer
    r = GdeltScraper(src, FakeHttp({url: "Your query was too short"}), db).fetch()
    assert r.status == "error" and "kein JSON" in r.error
    assert GdeltScraper(Source(id="e", name="E", type="gdelt"), FakeHttp(), db).fetch().status == "skipped"


class _S:
    def __init__(self, status=200):
        self.status, self.headers, self.calls = status, {}, []

    def get(self, url, **kw):
        self.calls.append(url)
        if url.endswith("/robots.txt"):
            return type("R", (), {"status_code": 404, "text": "", "headers": {}, "url": url, "encoding": "utf-8", "iter_content": lambda s, n: iter([b""]), "close": lambda s: None})()
        st = self.status
        return type("R", (), {"status_code": st, "text": "Forbidden", "headers": {}, "url": url, "encoding": "utf-8",
                              "iter_content": lambda s, n: iter([b"Forbidden"]), "close": lambda s: None})()


def test_http_403_is_blocked_without_retries_and_host_delay_applies():
    s = _S(403)
    c = HttpClient("UA", min_delay=2.0, session=s, sleep=lambda x: None, clock=lambda: 0.0, retries=2)
    r = c.get("https://db.example/x")
    assert r.blocked and "403" in r.error and len([u for u in s.calls if not u.endswith("robots.txt")]) == 1      # genau 1 Versuch, nie wiederholt/umgangen
    sleeps = []
    s2 = _S(200)
    c2 = HttpClient("UA", min_delay=2.0, session=s2, sleep=sleeps.append, clock=lambda: 0.0, host_delays={"api.gdeltproject.org": 6.0})
    c2.get("https://api.gdeltproject.org/a")
    c2.get("https://api.gdeltproject.org/b")
    c2.get("https://other.example/a")
    c2.get("https://other.example/b")
    assert 6.0 in sleeps and 2.0 in sleeps                               # GDELT 6 s, andere Hosts 2 s


# ------------------------------------------------------------------ Pipeline: Eskalation, robots-Pause, Funde je Quelle
def test_blocked_source_pause_escalates_and_robots_skip_pauses_24h(db, cfg):
    blocked = Source(id="b", name="B", type="rss", url="https://b.example/f", interval_minutes=10, seasonal=False)
    robots = Source(id="r", name="R", type="rss", url="https://r.example/f", interval_minutes=10, seasonal=False)
    routes = {"https://b.example/f": HttpResult(url="x", status=403, blocked=True, error="blocked (HTTP 403)"),
              "https://r.example/f": HttpResult(url="x", robots_disallowed=True, error="robots.txt disallows")}
    cfg2 = AppConfig(settings=cfg.settings, sources=[blocked, robots], keywords=cfg.keywords, env=cfg.env)
    clock = Clock()
    from app.intelligence.ai_analyzer import AIAnalyzer
    mk = lambda: Pipeline(cfg2, db, FakeHttp(routes), NotificationManager([FakeProvider()]), AIAnalyzer(db, cfg.settings.ai, None), now_fn=clock)   # noqa: E731
    pauses = []
    t_first = clock()
    mk().run()
    st = db.get_source_state("r")                                          # robots.txt-Sperre: 24 h Pause, KEIN Fehlerzähler
    assert st["consecutive_failures"] == 0 and 23.9 < (datetime.fromisoformat(st["blocked_until"]) - t_first).total_seconds() / 3600 < 24.1
    db.update_source_state("b", blocked_until=None, consecutive_failures=0, last_polled_at=None)
    for _ in range(3):
        mk().run()
        st = db.get_source_state("b")
        pauses.append(round((datetime.fromisoformat(st["blocked_until"]) - clock()).total_seconds() / 3600))
        clock.advance(hours=pauses[-1] + 1)
    assert pauses == [6, 12, 24]                                         # eskalierend, nie Umgehung


def test_source_items_recorded_and_zero_flagged_in_summary(db, cfg, tmp_path, monkeypatch):
    from app.main import _write_step_summary
    from app.pipeline import RunStats
    st = RunStats(source_items={"forum_all": 25, "vitrine": 0})
    f = tmp_path / "sum.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(f))
    _write_step_summary(st, NotificationManager([FakeProvider()]), None, "schedule", 12.0)
    text = f.read_text(encoding="utf-8")
    assert "| forum_all | 25 |" in text and "| vitrine | 0 ⚠ |" in text and "Trigger: `schedule`" in text and "12 Min." in text


# ------------------------------------------------------------------ Lauf-Protokoll, Watchdog, Ping
def test_run_log_gaps_watchdog_and_digest(db, cfg):
    from app.main import _watchdog
    from app.reports.daily_digest import build_digest
    now = utcnow()
    for mins_ago, trig in [(300, "schedule"), (290, "schedule"), (200, "workflow_dispatch"), (10, "schedule")]:
        db.record_run(now - timedelta(minutes=mins_ago), trig, 1, 5, 0, 0)
    rs = db.run_stats(now - timedelta(hours=24))
    assert rs["runs"] == 4 and round(rs["max_gap_min"]) == 190 and rs["triggers"] == {"schedule": 3, "workflow_dispatch": 1}
    text, _ = build_digest(db, cfg, now, 24)
    assert "Läufe in 24 h: 4" in text and "größte Lücke" in text and "unzuverlässig" in text
    prov = FakeProvider()
    mgr = NotificationManager([prov])
    _watchdog(cfg, db, mgr, 12.0, now)
    assert not prov.sent                                                 # normale Lücke -> still
    _watchdog(cfg, db, mgr, 190.0, now)
    _watchdog(cfg, db, mgr, 190.0, now + timedelta(hours=1))
    assert len(prov.sent) == 1 and "190 Min." in prov.sent[0].title and "RADAR_SELF_CHAIN" in prov.sent[0].message   # Cooldown
    _watchdog(cfg, db, mgr, 190.0, now + timedelta(hours=7))
    assert len(prov.sent) == 2


def test_healthcheck_ping_never_leaks_url(monkeypatch):
    url = "https://hc-ping.com/abcdef12-3456-7890-abcd-ef1234567890"
    monkeypatch.setenv("HEALTHCHECKS_URL", url)

    class S:
        def __init__(self, code=200, exc=None): self.code, self.exc, self.urls = code, exc, []
        def get(self, u, timeout=None):
            self.urls.append(u)
            if self.exc:
                raise self.exc
            return type("R", (), {"status_code": self.code})()
    s = S()
    assert ping(url, session=s) and s.urls == [url] and ping(url, failed=True, session=s) and s.urls[1].endswith("/fail")
    assert ping("", session=s) is False and ping(url, session=S(500)) is False
    assert ping(url, session=S(exc=requests.ConnectionError(url))) is False
    assert url not in redact(f"fehler {url}")                           # Secret-Filter maskiert die URL


# ------------------------------------------------------------------ Workflow: Selbst-Neustart-Kette
WF = yaml.safe_load((ROOT / ".github/workflows/monitor.yml").read_text(encoding="utf-8"))


def test_self_chain_step_is_bounded_and_safe():
    steps = WF["jobs"]["monitor"]["steps"]
    chain = next(s for s in steps if "Selbst-Neustart" in s.get("name", ""))
    cond = chain["if"]
    assert "!cancelled()" in cond and "RADAR_SELF_CHAIN == 'on'" in cond and "dry_run" in cond      # Abbruch/Dry-Run stoppen die Kette, opt-in
    assert "gh workflow run monitor.yml" in chain["run"] and "command=run" in chain["run"] and "MIN_SPACING" in chain["run"]
    assert "-lt 2" in chain["run"]                                                                  # Mindestabstand >= 2 Minuten
    assert steps[-1] is chain, "Die Kette muss der letzte Schritt sein (nach Speichern des States)"
    assert next(s for s in steps if s.get("id") == "t0")                                            # Startzeit für den Abstand
    assert WF["concurrency"]["cancel-in-progress"] is False and WF["permissions"]["actions"] == "write"
    text = (ROOT / ".github/workflows/monitor.yml").read_text(encoding="utf-8")
    assert "YOUTUBE_API_KEY" in text and "HEALTHCHECKS_URL" in text and "vars.RADAR_SELF_CHAIN" in text


def test_new_sources_registry_state(cfg):
    by = {s.id: s for s in cfg.sources}
    for sid in ("feuerwerk_db_neuheiten", "feuerwerk_db_videos", "shop_mueller"):
        assert not by[sid].enabled and "403" in by[sid].notes                  # Sperre respektiert
    assert all(not by[i].enabled for i in ("search_neuheiten", "search_discounter", "search_hersteller", "search_recht"))
    assert all(by[i].enabled and by[i].type == "gdelt" for i in ("gdelt_neuheiten", "gdelt_discounter", "gdelt_hersteller", "gdelt_recht"))
    assert not by["yt_pyro_phoenix"].fast and by["yt_pyro_phoenix"].interval_minutes == 10     # API-Quota schonen
    assert by["forum_all"].verified and by["forum_html_home"].verified and by["vitrine_neuheiten"].verified
