"""Tests der zusammengeführten Funktionen: Produkte, PDF, Sitemap, Such-RSS, Kachel-Selektor, Saison, Alert-Alter, KI-Kontotyp,
Berichtszeiten, XML-Sicherheit und Kalibrierung auf ECHTEN Forumdaten (Feed vom 02.12.2026)."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.config import AppConfig
from app.intelligence.ai_analyzer import AIAnalyzer
from app.intelligence.products import extract_products
from app.models import Source
from app.notifications.manager import NotificationManager
from app.pipeline import Pipeline
from app.reports.daily_digest import build_digest, maybe_send_digest
from app.scrapers.htmlwatch import HtmlWatchScraper
from app.scrapers.pdfwatch import PdfWatchScraper
from app.scrapers.rss import SearchRssScraper, build_search_url
from app.scrapers.sitemap import SitemapScraper, parse_sitemap
from app.scrapers.youtube import parse_youtube_feed
from app.utils.helpers import safe_xml_root, utcnow
from app.utils.http import HttpResult
from app.utils.pdftext import PRICE_RE, summarize_pdf
from tests.conftest import Clock, FakeAIClient, FakeHttp, FakeProvider, fixture_text
from tests.test_pipeline import FEED_URL, _feed, _item_xml, _setup

BRANDS = ["Funke", "Argento", "Iskra", "Albert", "Zena", "Lesli", "Nico", "Zink"]


def make_pdf(text: str) -> bytes:
    """Minimales gültiges PDF mit einer Textseite (Test-Hilfe)."""
    stream = f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


# ------------------------------------------------------------------ Produkte
def test_product_extraction_ignores_generic_and_finds_real_products():
    assert extract_products("Funke Neuheiten 2026", "", BRANDS) == []
    assert extract_products("Funke und Argento Katalog", "", BRANDS) == []
    assert extract_products("Fragen - Interview mit Zink-Feuerwerk", "", BRANDS) == []
    z = extract_products("Zena Vuurwerk Belgien (Neuheiten 2026)", "Hier seht ihr die Zena Vuurwerk - Fan Box (Neuheit 2026)!", BRANDS)
    assert [p["canonical_name"] for p in z] == ["Zena Fan Box"]
    g = extract_products("Funke Iskra Gatling Brocade 570 Schuss", "", BRANDS)
    assert g[0]["canonical_name"] == "Funke Gatling Brocade 570"
    fin = extract_products("Finale", "die Funke Elegant Night und 2x die Funke Goldbomber", BRANDS)
    assert {p["canonical_name"] for p in fin} == {"Funke Elegant Night", "Funke Goldbomber"}
    art = extract_products("Funke Fan Box", "Art.-Nr. FK-1234", BRANDS)
    assert art[0]["article_number"] == "FK-1234" and art[0]["confidence"] == 0.95


def test_same_product_from_two_source_families_is_matched_across_brand_order(db):
    a = extract_products("Argento Funke Feuerwerk Nebula Fächerbatterie", "", BRANDS)[0]
    b = extract_products("Funke Nebula Fächerbatterie im Test", "", BRANDS)[0]
    assert a["product_id"] == b["product_id"]
    assert db.record_product_mention(a, "i1", "feuerwerksvitrine") == (1, True)
    assert db.record_product_mention(b, "i2", "feuerwerk-forum") == (2, False)
    assert db.record_product_mention(b, "i2", "feuerwerk-forum") == (2, False)       # idempotent


# ------------------------------------------------------------------ PDF
def test_pdf_summary_extracts_prices_articles_and_brands():
    pdf = make_pdf("Funke Fan Box Art.-Nr. FK-1234 nur 19,99 EUR - Neuheit 2026")
    s = summarize_pdf(pdf, ["Funke"], ["Neuheit"])
    assert s and s.has_text and s.pages == 1 and "19,99" in s.prices and "FK-1234" in s.articles and "Funke" in s.brands
    assert summarize_pdf(b"<html>kein pdf</html>", ["Funke"], []) is None
    blank = summarize_pdf(make_pdf(""), ["Funke"], [])
    assert blank and not blank.has_text and "Bild-PDF" in blank.text
    assert PRICE_RE.findall("Preis 1.299,00 € und 4,99 EUR") == ["1.299,00", "4,99"]


def test_pdfwatch_detects_changes(db):
    src = Source(id="p", name="Prospekt", type="pdf_watch", url="https://x.de/p.pdf")
    from app.config import load_config
    kw = load_config(load_dotenv=False).keywords
    v1 = make_pdf("Lidl Funke Batterie 9,99 EUR"+" Gültig bis Silvester, solange der Vorrat reicht, Abgabe nur an Erwachsene.")
    sc = lambda data: PdfWatchScraper(src, FakeHttp({src.url: HttpResult(url=src.url, status=200, content=data, text="")}), db, kw)   # noqa: E731
    r1 = sc(v1).fetch()
    assert r1.status == "ok" and len(r1.items) == 1 and "9,99" in r1.items[0].text and r1.items[0].extra["is_pdf"]
    db.update_source_state("p", page_hash=r1.page_hash)
    assert sc(v1).fetch().items == []                                                   # unverändert -> nichts
    r3 = sc(make_pdf("Lidl Funke Batterie 7,99 EUR"+" Gültig bis Silvester, solange der Vorrat reicht, Abgabe nur an Erwachsene.")).fetch()
    assert len(r3.items) == 1 and "7,99" in r3.items[0].text
    assert sc(b"kein pdf").fetch().status == "error"


# ------------------------------------------------------------------ HTML-Kacheln, PDF-Anreicherung, mehrere Seiten
SHOP = ('<html><title>Neuheiten 2026</title><body><nav><a href="/shop/raketen-21.html">Raketen</a></nav>'
        '<div class="p"><a href="/img.html"><img src="x.jpg"></a><h4><a href="/shop/funke-nebula.html">Argento Funke Nebula Fächerbatterie</a></h4>'
        '<p>die große, neue Fächerbatterie von Funke 2026</p><span>23,99 €</span></div>'
        '<div class="p"><h4><a href="/shop/nico-rooftop.html">Nico Rooftop XXL Fächerbatterie</a></h4><span>59,99 €</span></div>'
        '<a href="/files/flyer.pdf">Flyer 2026</a></body></html>')


def test_link_selector_keeps_only_product_tiles_and_extracts_price(db):
    src = Source(id="v", name="Vitrine", type="retailer_site", url="https://s.de/shop/neuheiten-2026.html",
                 extraction={"link_selector": 'h4 a[href*="/shop/"]', "same_domain_only": True})
    r = HtmlWatchScraper(src, FakeHttp({src.url: SHOP}), db).fetch()
    assert [i.title for i in r.items] == ["Argento Funke Nebula Fächerbatterie", "Nico Rooftop XXL Fächerbatterie"]
    assert r.items[0].extra["price"] == "23,99" and "Fächerbatterie von Funke" in r.items[0].text


def test_multi_page_fetch_and_page_param(db):
    src = Source(id="v", name="V", type="retailer_site", url="https://s.de/n.html", extraction={"pages": 2, "link_selector": "h4 a"})
    p2 = '<html><body><h4><a href="/shop/zweite-seite.html">Zweite Seite Produkt</a></h4></body></html>'
    http = FakeHttp({src.url: SHOP, "https://s.de/n.html?page=1": p2})
    r = HtmlWatchScraper(src, http, db).fetch()
    assert any("Zweite Seite" in i.title for i in r.items) and len(http.calls) == 2


def test_pdf_links_are_analyzed_only_after_baseline_and_limited(db):
    from app.config import load_config
    kw = load_config(load_dotenv=False).keywords
    html = ('<html><body><a href="/a.pdf">Katalog A</a><a href="/b.pdf">Katalog B</a><a href="/c.pdf">Katalog C</a></body></html>')
    pdf = HttpResult(url="x", status=200, content=make_pdf("Funke Katalog 12,50 EUR Neuheit"+" Alle Artikel nur solange der Vorrat reicht, Preise inklusive Mehrwertsteuer."), text="")
    routes = {"https://s.de/": html, "https://s.de/a.pdf": pdf, "https://s.de/b.pdf": pdf, "https://s.de/c.pdf": pdf}
    src = Source(id="s", name="S", type="retailer_site", url="https://s.de/", extraction={"pdf_max_per_run": 2})
    http = FakeHttp(routes)
    HtmlWatchScraper(src, http, db, kw).fetch()
    assert not any(c.endswith(".pdf") for c in http.calls), "Im Baseline-Lauf werden keine PDFs geladen"
    db.update_source_state("s", baseline_done=1)
    http2 = FakeHttp(routes)
    r = HtmlWatchScraper(src, http2, db, kw).fetch()
    assert sum(c.endswith(".pdf") for c in http2.calls) == 2                            # Limit pro Lauf
    texts = [i.text for i in r.items if i.extra.get("pdf_text")]
    assert len(texts) == 2 and "12,50" in texts[0]


# ------------------------------------------------------------------ Sitemap / Such-RSS / XML-Sicherheit
SITEMAP = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           '<url><loc>https://s.de/alt/feuerwerk-katalog</loc><lastmod>2025-01-01</lastmod></url>'
           '<url><loc>https://s.de/impressum</loc><lastmod>2026-12-01</lastmod></url>'
           '<url><loc>https://s.de/shop/funke-neuheit-2026</loc><lastmod>2026-11-30</lastmod></url>'
           '<url><loc>https://s.de/shop/argento-neuheiten</loc><lastmod>2026-12-01</lastmod></url></urlset>')


def test_sitemap_newest_first_filtered_and_index_supported(db):
    kind, entries = parse_sitemap(SITEMAP)
    assert kind == "urlset" and len(entries) == 4
    src = Source(id="sm", name="SM", type="sitemap", url="https://s.de/sitemap.xml", include_pattern="neuheit|katalog",
                 extraction={"max_items": 2})
    r = SitemapScraper(src, FakeHttp({src.url: SITEMAP}), db).fetch()
    assert [i.url for i in r.items] == ["https://s.de/shop/argento-neuheiten", "https://s.de/shop/funke-neuheit-2026"]
    idx = ('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>https://s.de/sm1.xml</loc>'
           '<lastmod>2026-12-01</lastmod></sitemap></sitemapindex>')
    r2 = SitemapScraper(src, FakeHttp({src.url: idx, "https://s.de/sm1.xml": SITEMAP}), db).fetch()
    assert len(r2.items) == 2


def test_xml_with_doctype_entities_is_rejected(db):
    evil = '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaa">]><urlset><url><loc>&a;</loc></url></urlset>'
    with pytest.raises(ValueError):
        safe_xml_root(evil)
    src = Source(id="sm", name="SM", type="sitemap", url="https://s.de/sitemap.xml")
    assert SitemapScraper(src, FakeHttp({src.url: evil}), db).fetch().status == "error"
    with pytest.raises(ValueError):
        parse_youtube_feed(evil, "y")


def test_search_rss_year_templating(db):
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    url = build_search_url("Feuerwerk Neuheiten {year} OR {next_year}", now)
    assert "2026" in url and "2027" in url and url.startswith("https://news.google.com/rss/search?q=") and "ceid=DE:de" in url
    # Jahreswechsel zählt in Berliner Zeit: 31.12. 22:30 UTC = 23:30 Berlin (noch 2026), 23:30 UTC = 00:30 Berlin (schon 2027)
    assert "2027" in build_search_url("Prospekt {next_year}", datetime(2026, 12, 31, 22, 30, tzinfo=timezone.utc))
    assert "2028" in build_search_url("Prospekt {next_year}", datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc))
    rss = ('<rss version="2.0"><channel><title>N</title><item><title>Lidl Feuerwerk Prospekt 2026</title>'
           '<link>https://news.google.com/rss/articles/abc</link><guid>g1</guid><description>x</description></item></channel></rss>')
    src = Source(id="s", name="Suche", type="search_rss", query="Feuerwerk {year}")
    real_url = build_search_url(src.query)
    r = SearchRssScraper(src, FakeHttp({real_url: rss}), db).fetch()
    assert r.status == "ok" and r.items[0].title.startswith("Lidl")
    assert SearchRssScraper(Source(id="e", name="E", type="search_rss"), FakeHttp(), db).fetch().status == "skipped"


# ------------------------------------------------------------------ Saison, Alert-Alter, Produkt-Pipeline
def _pipe(db, cfg, feed=None, ai=None, provs=None):
    cfg2, clock, http, prov, aiobj, mk = _setup(db, cfg, feed or _feed(), ai, providers=provs)
    return cfg2, clock, http, prov, aiobj, mk


def test_season_factor(db, cfg):
    cfg2, clock, http, prov, ai, mk = _pipe(db, cfg)
    p = mk()
    src = Source(id="x", name="X", type="rss", interval_minutes=120)
    assert p._season_factor(src, datetime(2026, 12, 1, tzinfo=timezone.utc)) == 0.5
    assert p._season_factor(src, datetime(2026, 1, 3, tzinfo=timezone.utc)) == 0.5          # Saisonende 05.01.
    assert p._season_factor(src, datetime(2026, 7, 1, tzinfo=timezone.utc)) == 2.0
    assert p._season_factor(Source(id="y", name="Y", type="rss", seasonal=False), datetime(2026, 7, 1, tzinfo=timezone.utc)) == 1.0
    db.update_source_state("x", last_polled_at=(clock() - timedelta(minutes=70)).isoformat())
    assert p._due(src, clock())                                   # in Saison 60 min statt 120
    db.update_source_state("x", last_polled_at=(clock() - timedelta(minutes=40)).isoformat())
    assert not p._due(src, clock())


def test_old_items_do_not_push_but_land_in_digest(db, cfg):
    cfg2, clock, http, prov, ai, mk = _pipe(db, cfg, ai=None)
    mk().run()
    clock.advance(minutes=15)
    old = _item_xml(73801, "Lidl Feuerwerk Prospekt 2026/27 ist online", "Der neue Lidl Prospekt", 0,
                    minutes_ago_iso="Fri, 20 Nov 2026 10:00:00 +0000")      # 11 Tage alt
    http.routes[FEED_URL] = _feed(old)
    mk().run()
    row = db.conn.execute("select notif_status, priority_score from items where external_id='73801'").fetchone()
    assert row["notif_status"] == "stale" and row["priority_score"] >= 75 and not prov[0].sent
    text, meta = build_digest(db, cfg, clock(), 24)
    assert "Lidl Feuerwerk Prospekt" in text and meta["top"] >= 1


def test_product_cross_source_new_product_flag_and_notification(db, cfg):
    cfg2, clock, http, prov, ai, mk = _pipe(db, cfg, ai=None)
    mk().run()
    clock.advance(minutes=15)
    http.routes[FEED_URL] = _feed(_item_xml(73900, "Funke Nebula Fächerbatterie – erste Eindrücke", "Die neue Funke Nebula Fächerbatterie im Test, Neuheit 2026, Prospekt von Lidl", 0))
    mk().run()
    msgs = [n for n in prov[0].sent if "Nebula" in n.title]
    assert msgs and "Neues Produkt: Funke Nebula Fächerbatterie" in msgs[0].message
    assert db.conn.execute("select count(*) from products where canonical_name like '%Nebula%'").fetchone()[0] == 1
    # Dasselbe Produkt aus anderer Quellen-Familie -> kein "neu" mehr, aber Cross-Source-Hinweis
    from app.scrapers.htmlwatch import HtmlWatchScraper  # noqa: F401
    cfg2.sources.append(Source(id="vit", name="Vitrine", type="retailer_site", family="feuerwerksvitrine", url="https://v.de/n.html", priority=4,
                               interval_minutes=10, extraction={"link_selector": "h4 a"}))
    http.routes["https://v.de/n.html"] = '<html><body><h4><a href="/shop/x.html">Argento Funke Feuerwerk Nebula Fächerbatterie</a></h4><span>23,99 €</span></body></html>'
    db.update_source_state("vit", baseline_done=1, last_polled_at=(clock() - timedelta(hours=1)).isoformat())
    clock.advance(minutes=15)
    mk().run()
    an = json.loads(db.conn.execute("select analysis from items where url like '%v.de%'").fetchone()[0])
    assert any("Quellen-Familien" in r for r in an["reasons"]) and not an["new_products"]


def test_source_stats_are_recorded(db, cfg):
    cfg2, clock, http, prov, ai, mk = _pipe(db, cfg)
    mk().run()
    st = db.get_source_state("forum_all")
    assert st["total_checks"] == 1 and st["items_discovered"] == 6 and st["total_errors"] == 0


# ------------------------------------------------------------------ KI: Kontotyp, Tagesbericht-Einordnung
def test_ai_account_tier_and_budget(db, cfg):
    ai_cfg = {k: v for k, v in cfg.settings.ai.items() if k != "daily_budget"}
    a = AIAnalyzer(db, ai_cfg, FakeAIClient())
    assert a.tier() == "credits" and a.daily_budget() == 600                      # Nutzer-Angabe (Guthaben gekauft)
    b = AIAnalyzer(db, ai_cfg, FakeAIClient(key_info={"is_free_tier": True, "label": "k"}))
    b.sync_remote_budget()
    assert b.tier() == "free" and b.daily_budget() == 40                          # OpenRouter-Meldung hat Vorrang (sicherer Wert)
    db.kv_set("ai_tier", "credits")
    c = AIAnalyzer(db, {**ai_cfg, "account_has_credits": False}, FakeAIClient(key_info={"is_free_tier": False}))
    c.sync_remote_budget()
    assert c.tier() == "credits"
    assert AIAnalyzer(db, {**ai_cfg, "daily_budget": 5}, FakeAIClient()).daily_budget() == 5


def test_digest_ai_summary_is_sanitized_cached_and_optional(db, cfg):
    cl = FakeAIClient()
    a = AIAnalyzer(db, cfg.settings.ai, cl)
    items = [{"title": "Lidl Prospekt", "summary": "Neuer Prospekt", "score": 90}]
    out = a.digest_summary(items)
    assert out and "evil" not in out["fazit"] and out["ideen"][:1] == ["Prospekt-Check"]
    n = len(cl.calls)
    assert a.digest_summary(items) == out and len(cl.calls) == n                   # Cache
    assert AIAnalyzer(db, cfg.settings.ai, None).digest_summary(items) is None      # ohne KI -> None, kein Absturz


def test_digest_contains_ai_section_only_when_available(db, cfg):
    cfg2, clock, http, prov, ai, mk = _pipe(db, cfg, ai=FakeAIClient())
    mk().run()
    clock.advance(minutes=15)
    http.routes[FEED_URL] = _feed(_item_xml(73801, "Lidl Feuerwerk Prospekt 2026/27 ist online", "Lidl Prospekt mit Funke", 0))
    mk().run()
    with_ai, _ = build_digest(db, cfg, clock(), 24, ai=ai)
    assert "KI-Einordnung" in with_ai and "Heute gab es einen Prospekt" in with_ai
    without, _ = build_digest(db, cfg, clock(), 24, ai=None)
    assert "KI-Einordnung" not in without


def test_two_daily_digest_slots_and_no_repeats(db, cfg):
    cfg2, clock, http, prov, ai, mk = _pipe(db, cfg, ai=None)
    mk().run()
    clock.advance(minutes=15)
    http.routes[FEED_URL] = _feed(_item_xml(73801, "Lidl Feuerwerk Prospekt 2026/27 ist online", "Lidl Prospekt", 0))
    mk().run()
    notifier = NotificationManager([FakeProvider()])
    clock.t = datetime(2026, 12, 1, 7, 30, tzinfo=timezone.utc)                      # 08:30 Berlin
    clock.t = clock.t.replace(day=1)
    assert maybe_send_digest(db, cfg, notifier, clock(), send=True) is not None      # Slot 8
    assert maybe_send_digest(db, cfg, notifier, clock(), send=True) is None
    clock.t = datetime(2026, 12, 1, 19, 30, tzinfo=timezone.utc)                     # 20:30 Berlin -> Slot 20
    assert maybe_send_digest(db, cfg, notifier, clock(), send=True) is not None
    digests = [n for n in notifier.providers[0].sent if n.kind == "digest"]
    assert len(digests) == 2 and "Zeitraum: seit" in digests[1].long_message         # nur Neues seit dem ersten Bericht


# ------------------------------------------------------------------ Kalibrierung auf ECHTEN Daten (Feed vom 02.12.2026)
def test_calibration_on_real_forum_data(db, cfg):
    cfg2, clock, http, prov, ai, mk = _setup(db, cfg, fixture_text("forum_all.rss"), None)
    mk().run()                                            # Baseline = echter Feed vom 01.12.
    clock.advance(minutes=15)
    http.routes[FEED_URL] = fixture_text("forum_all_dec02.rss")
    s = mk().run()
    assert s.new_items >= 4
    score = {r["title"][:25]: r["priority_score"] for r in db.conn.execute("select title, priority_score from items")}
    get = lambda start: next(v for k, v in score.items() if k.startswith(start))   # noqa: E731
    # Off-Topic/Smalltalk/Werbung darf nie pushen und liegt klar unter Relevantem
    assert get("Wetterthread") < 30 and get("All die toten") < 30 and get("[2026] Berichte") < 30
    assert get("Feuerwerk zum Wunschpreis") < 40                     # Werbe-Thread eines Händlers
    # Händler-/Prospekt-Thema schlägt Smalltalk; Hersteller-Interview schlägt "Wie lerne ich ..."-Fragen
    assert get("Hagebaumarkt") > get("Kat. F1 in Läden") > get("All die toten")
    assert get("Fragen - Interview") >= get("Feuerwerks wissen lernen")
    assert all(n.priority >= 3 for n in prov[0].sent) and len(prov[0].sent) <= 2   # kein Spam
