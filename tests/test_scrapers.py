"""Scraper-Tests. Forum-RSS: ECHTE am 01.12.2026 erfasste Daten. YouTube/Forum-HTML: synthetische Fixtures (gemockt)."""
import xml.etree.ElementTree as ET

from app.models import Source
from app.scrapers.discovery import discover_feeds, parse_channel_page, resolve_youtube_channel
from app.scrapers.forum import (ForumListScraper, ForumRssScraper, last_page_url, parse_forum_feed, parse_posts,
                                parse_thread_rows)
from app.scrapers.htmlwatch import HtmlWatchScraper, extract_links
from app.scrapers.rss import parse_generic_feed
from app.scrapers.youtube import YouTubeScraper, parse_youtube_feed, title_matches
from app.utils.helpers import canonical_url, forum_thread_id, parse_int_de, youtube_ids
from app.utils.http import HttpClient, HttpResult
from tests.conftest import FakeHttp, fixture_text


# ------------------------------------------------------------------ Forum RSS (reale Daten)
def test_forum_rss_extraction_real_feed():
    items = parse_forum_feed(fixture_text("forum_all.rss"), "forum_all")
    assert len(items) == 6
    by_id = {i.external_id: i for i in items}
    hage = by_id["73673"]
    assert hage.title == "Hagebaumarkt 2026/27" and hage.reply_count == 123 and hage.author == "MoritzS"
    assert hage.youtube_ids == ["aprWJEadCEY"]
    assert "Prospekt" in hage.text and "<" not in hage.text
    assert by_id["73768"].reply_count == 0          # slash:comments fehlt -> 0
    assert by_id["22882"].reply_count == 1049       # uralter, wiederbelebter Thread
    assert hage.url == "https://www.feuerwerk-forum.de/thema/hagebaumarkt-2026-27.73673/"


def test_forum_rss_scraper_uses_http_and_detects_non_rss(db):
    src = Source(id="forum_all", name="F", type="forum_rss", url="https://x/forum/-/index.rss", family="ff")
    ok = ForumRssScraper(src, FakeHttp({src.url: fixture_text("forum_all.rss")}), db).fetch()
    assert ok.status == "ok" and len(ok.items) == 6
    bad = ForumRssScraper(src, FakeHttp({src.url: "<html>Login</html>"}), db).fetch()
    assert bad.status == "error"
    down = ForumRssScraper(src, FakeHttp({}), db).fetch()
    assert down.status == "error"


# ------------------------------------------------------------------ Forum HTML / Thread (gemockt)
def test_forum_thread_rows_parse_views_and_german_thousands():
    rows = {r.external_id: r for r in parse_thread_rows(fixture_text("forum_home.html"))}
    assert rows["73673"].reply_count == 123 and rows["73673"].view_count == 12345
    assert rows["72591"].reply_count == 2158 and rows["72591"].view_count == 219512


def test_forum_list_scraper_flags_structure_change(db):
    src = Source(id="home", name="H", type="forum_html", url="https://x/", family="ff")
    assert ForumListScraper(src, FakeHttp({src.url: fixture_text("forum_home.html")}), db).fetch().status == "ok"
    assert ForumListScraper(src, FakeHttp({src.url: "<html><body>nichts</body></html>"}), db).fetch().status == "error"


def test_thread_posts_and_last_page():
    posts = parse_posts(fixture_text("forum_thread_page.html"))
    assert [p["author"] for p in posts] == ["Anna", "Ben", "Chris"]
    assert "Zitat" not in posts[1]["text"] and "Funke" in posts[1]["text"]
    assert last_page_url("https://x/thema/a-b.5/", 0, 20).endswith("/thema/a-b.5/")
    assert last_page_url("https://x/thema/a-b.5/", 123, 20).endswith("/page-7")      # 124 Beiträge / 20 -> Seite 7


# ------------------------------------------------------------------ YouTube (gemockt)
def test_youtube_feed_parsing():
    title, items = parse_youtube_feed(fixture_text("youtube_feed.xml"), "yt_x", "competitor")
    assert title == "Test Pyro Kanal" and len(items) == 2
    v = items[0]
    assert v.external_id == "AAAAAAAAAAA" and v.view_count == 15000 and v.extra["ratings"] == 900
    assert v.kind == "video" and v.published_at.year == 2026


def test_youtube_scraper_verifies_channel_title(db):
    feed = fixture_text("youtube_feed.xml")
    url = "https://www.youtube.com/feeds/videos.xml?channel_id=UCtestTESTtestTESTtest12"
    good = Source(id="y1", name="Y", type="youtube_channel", channel_id="UCtestTESTtestTESTtest12", expected_title="Test Pyro")
    assert YouTubeScraper(good, FakeHttp({url: feed}), db).fetch().status == "ok"
    wrong = Source(id="y2", name="Y", type="youtube_channel", channel_id="UCtestTESTtestTESTtest12", expected_title="Pyro Phoenix")
    r = YouTubeScraper(wrong, FakeHttp({url: feed}), db).fetch()
    assert r.status == "error" and "passt nicht" in r.error          # ähnlich benannter Kanal wird abgelehnt
    assert title_matches("PyroStop", "PYRO-STOP official") and not title_matches("Pyro Phoenix", "Pyro Stop")


def test_youtube_unconfigured_is_skipped_not_failed(db):
    s = Source(id="y3", name="Y", type="youtube_channel", expected_title="X")
    r = YouTubeScraper(s, FakeHttp(), db).fetch()
    assert r.status == "skipped"


def test_channel_resolution_from_page():
    html = ('<html><head><link rel="canonical" href="https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv">'
            '<meta property="og:title" content="Mein Kanal"></head></html>')
    assert parse_channel_page(html) == ("UCabcdefghijklmnopqrstuv", "Mein Kanal")
    http = FakeHttp({"https://www.youtube.com/@mein": html})
    assert resolve_youtube_channel(http, "mein")[:2] == ("UCabcdefghijklmnopqrstuv", "Mein Kanal")
    assert resolve_youtube_channel(FakeHttp({"https://www.youtube.com/@x": "<html></html>"}), "x")[0] is None


# ------------------------------------------------------------------ Generisch / HTML-Watch
def test_generic_rss_and_feed_discovery():
    rss = ('<rss version="2.0"><channel><title>N</title><item><title>Neuheiten 2026</title><link>https://n.de/a?utm_source=x</link>'
           '<guid>g1</guid><description>Text</description><pubDate>Mon, 30 Nov 2026 10:00:00 +0000</pubDate></item></channel></rss>')
    items = parse_generic_feed(rss, "news")
    assert len(items) == 1 and items[0].url == "https://n.de/a"
    assert discover_feeds('<link rel="alternate" type="application/rss+xml" href="/feed.xml">', "https://s.de/") == ["https://s.de/feed.xml"]


def test_html_watch_link_extraction_and_page_change(db):
    html = ('<html><title>Shop</title><body><h2>Neu</h2><a href="/prospekt.pdf">Prospekt 2026</a>'
            '<a href="/impressum">Impressum</a><a href="https://fremd.de/x">Fremd</a><a href="#top">Top</a></body></html>')
    links, title = extract_links(html, "https://s.de/", {"link_exclude": ["impressum"], "same_domain_only": True})
    assert links == [("https://s.de/prospekt.pdf", "Prospekt 2026")] and title == "Shop"
    src = Source(id="s", name="S", type="retailer_site", url="https://s.de/", extraction={"watch_page_hash": True})
    r1 = HtmlWatchScraper(src, FakeHttp({src.url: html}), db).fetch()
    assert r1.status == "ok" and r1.page_hash and not any(i.kind == "page_change" for i in r1.items)
    db.update_source_state("s", page_hash=r1.page_hash)
    changed = html.replace("<h2>Neu</h2>", "<h2>Neu</h2><h2>Weihnachtsaktion</h2>")
    r2 = HtmlWatchScraper(src, FakeHttp({src.url: changed}), db).fetch()
    assert any(i.kind == "page_change" for i in r2.items)


def test_scraper_exceptions_are_isolated(db):
    class Boom(FakeHttp):
        def get(self, *a, **k):
            raise RuntimeError("kaputt")
    src = Source(id="s", name="S", type="rss", url="https://x/f")
    from app.scrapers.rss import RssScraper
    r = RssScraper(src, Boom(), db).fetch()
    assert r.status == "error" and "RuntimeError" in r.error


# ------------------------------------------------------------------ Helfer / HTTP-Client
def test_helpers():
    assert forum_thread_id("https://www.feuerwerk-forum.de/thema/x-y.73673/page-3") == 73673
    assert canonical_url("https://A.de/thema/x.12/page-2?utm_source=a#p") == "https://a.de/thema/x.12/"
    assert youtube_ids("https://youtu.be/aprWJEadCEY") == ["aprWJEadCEY"]
    assert parse_int_de("219.512") == 219512 and parse_int_de("abc") is None


class _Resp:
    def __init__(self, status=200, text="", headers=None, url="https://h/x"):
        self.status_code, self.text, self.headers, self.url, self.encoding = status, text, headers or {}, url, "utf-8"
        self._b = text.encode()

    def iter_content(self, n):
        yield self._b

    def close(self):
        pass


class _Sess:
    def __init__(self, responses):
        self.responses, self.headers, self.calls = list(responses), {}, []

    def get(self, url, **kw):
        self.calls.append(url)
        if url.endswith("/robots.txt"):
            return self.robots
        return self.responses.pop(0)


def _client(sess, sleeps=None):
    return HttpClient("UA", min_delay=2.0, session=sess, sleep=(sleeps.append if sleeps is not None else (lambda s: None)),
                      clock=lambda: 0.0, retries=2)


def test_http_respects_robots_ratelimit_retry_and_blocks():
    s = _Sess([_Resp(200, "ok")])
    s.robots = _Resp(200, "User-agent: *\nDisallow: /privat/")
    c = _client(s)
    assert c.get("https://h/privat/x").robots_disallowed
    assert c.get("https://h/ok").ok
    # Retry bei 503 -> dann Erfolg; Rate-Limit-Sleep wurde aufgerufen
    s2 = _Sess([_Resp(503, "x"), _Resp(200, "fertig")])
    s2.robots = _Resp(404)
    sleeps: list = []
    r = _client(s2, sleeps).get("https://h/a")
    assert r.ok and r.text == "fertig" and sleeps
    # Cloudflare-Blockade wird erkannt, nicht umgangen (kein Retry)
    s3 = _Sess([_Resp(403, "<title>Just a moment...</title> cf-chl")])
    s3.robots = _Resp(404)
    b = _client(s3).get("https://h/b")
    assert b.blocked and len(s3.calls) == 2      # robots.txt + genau 1 Anfrage
    # robots.txt 5xx -> vorsichtshalber alles verboten
    s4 = _Sess([_Resp(200, "x")])
    s4.robots = _Resp(500)
    assert _client(s4).get("https://h/c").robots_disallowed


def test_youtube_ids_survive_feedparser_iframe_stripping():
    """Nur eingebettete Videos (iframe ohne Textlink) müssen erkannt werden - feedparser entfernt iframes."""
    xml = ('<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><title>t</title><item>'
           '<title>Effekt?</title><link>https://www.feuerwerk-forum.de/thema/effekt.73767/</link><guid>g</guid>'
           '<content:encoded><![CDATA[Kann jemand das zuordnen? <iframe src="https://www.youtube.com/embed/sqpQY4aABYA?start=5666"></iframe>]]></content:encoded>'
           '</item></channel></rss>')
    items = parse_forum_feed(xml, "f")
    assert items[0].youtube_ids == ["sqpQY4aABYA"]
    escaped = xml.replace("<![CDATA[", "").replace("]]>", "").replace('<iframe src="https://www.youtube.com/embed/sqpQY4aABYA?start=5666"></iframe>',
                                                                    "&lt;iframe src=&quot;https://www.youtube.com/embed/sqpQY4aABYA&quot;&gt;&lt;/iframe&gt;")
    assert parse_forum_feed(escaped, "f")[0].youtube_ids == ["sqpQY4aABYA"]
