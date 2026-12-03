"""End-to-End über mehrere Läufe (Fake-HTTP/Provider/KI): Baseline, neu vs. Update, Duplikatschutz, Fehlerisolation."""
import re

import yaml

from app.config import AppConfig
from app.database import Database
from app.intelligence.ai_analyzer import AIAnalyzer
from app.models import Source
from app.notifications.manager import NotificationManager
from app.pipeline import Pipeline
from app.reports.daily_digest import build_digest, maybe_send_digest
from tests.conftest import Clock, FakeAIClient, FakeHttp, FakeProvider, fixture_text

FEED_URL = "https://www.feuerwerk-forum.de/forum/-/index.rss"


def _item_xml(tid, title, text, replies, minutes_ago_iso="Tue, 01 Dec 2026 15:00:00 +0000", author="User"):
    slash = f"<slash:comments>{replies}</slash:comments>" if replies else ""
    link = f"https://www.feuerwerk-forum.de/thema/t.{tid}/"
    return (f"<item><title>{title}</title><pubDate>{minutes_ago_iso}</pubDate><link>{link}</link><guid>{link}</guid>"
            f"<dc:creator>{author}</dc:creator><content:encoded><![CDATA[{text}]]></content:encoded>{slash}</item>")


def _feed(extra_items="", hage_replies=123):
    base = fixture_text("forum_all.rss")
    base = base.replace("<slash:comments>123</slash:comments>", f"<slash:comments>{hage_replies}</slash:comments>")
    return base.replace("</channel>", extra_items + "</channel>")


def _setup(db, cfg, feed, ai_client=None, providers=None):
    cfg2 = AppConfig(settings=cfg.settings, sources=[Source(id="forum_all", name="FEUERWERK.net Forum", type="forum_rss", url=FEED_URL,
                                                            family="feuerwerk-forum", priority=4, interval_minutes=10)],
                     keywords=cfg.keywords, env=cfg.env)
    cfg2.settings.deep_fetch["enabled"] = False
    prov = providers if providers is not None else [FakeProvider()]
    clock = Clock()
    ai = AIAnalyzer(db, cfg.settings.ai, ai_client)
    http = FakeHttp({FEED_URL: feed})
    pipe_factory = lambda: Pipeline(cfg2, db, http, NotificationManager(prov), ai, now_fn=clock)   # noqa: E731
    return cfg2, clock, http, prov, ai, pipe_factory


def test_full_lifecycle(db, cfg):
    cfg2, clock, http, prov, ai, mk = _setup(db, cfg, _feed(), FakeAIClient())
    provider = prov[0]
    # ---- Lauf 1: Baseline -> merkt sich alles, sendet NICHTS
    s1 = mk().run()
    assert s1.baseline_items == 6 and s1.notified == 0 and not provider.sent and db.count_items() == 6
    assert db.get_item(db.conn.execute("select id from items limit 1").fetchone()[0])["notif_status"] == "baseline"
    # ---- Lauf 2 (+15 min): unveränderter Feed -> keine Funde, keine Nachrichten
    clock.advance(minutes=15)
    s2 = mk().run()
    assert s2.new_items == 0 and s2.updated_items == 0 and s2.notified == 0
    # ---- Lauf 3: neuer Lidl-Prospekt-Thread + Funke-Neuheiten + Kleinanzeige; Hagebau-Thread bekommt +60 Antworten
    clock.advance(minutes=15)
    extra = (_item_xml(73801, "Lidl Feuerwerk Prospekt 2026/27 ist online", "Der neue Lidl Prospekt ist da, mit Funke und Argento.", 0)
             + _item_xml(73802, "Funke Neuheiten 2027 Katalog", "Funke hat den Katalog mit Neuheiten veröffentlicht.", 0)
             + _item_xml(73803, "Verkaufe Zündanlage", "Biete Zündanlage zum Verkauf.", 0))
    http.routes[FEED_URL] = _feed(extra, hage_replies=183)
    s3 = mk().run()
    assert s3.new_items == 3 and s3.updated_items == 1
    titles = [n.title for n in provider.sent]
    assert any("Lidl" in t for t in titles) and any("Funke" in t for t in titles)
    assert not any("Zündanlage" in t for t in titles), "Kleinanzeigen dürfen nicht pushen"
    lidl = next(n for n in provider.sent if "Lidl" in n.title)
    assert lidl.click_url.endswith("t.73801/") and lidl.priority >= 4 and "KI-Zusammenfassung" in lidl.message
    assert "Erkannt:" in lidl.message and "Europe/Berlin" in lidl.message
    # Hagebau (alter Thread, +60 Antworten in 30 min) wird dank Hype relevant -> max. 1 Nachricht pro Thread
    assert sum("Hagebaumarkt" in n.title for n in provider.sent) <= 1
    sent_after_3 = len(provider.sent)
    # ---- Lauf 4: identischer Feed -> KEINE Duplikate
    clock.advance(minutes=15)
    s4 = mk().run()
    assert s4.notified == 0 and len(provider.sent) == sent_after_3
    # ---- Lauf 5: viele neue Antworten im bereits gemeldeten Lidl-Thread, nach Cooldown -> Update-Meldung statt "neu"
    clock.advance(hours=4)
    extra2 = extra.replace("<slash:comments>", "<slash:comments>")  # unverändert
    feed5 = _feed(extra.replace(
        "Lidl Feuerwerk Prospekt 2026/27 ist online</title><pubDate>Tue, 01 Dec 2026 15:00:00 +0000</pubDate><link>https://www.feuerwerk-forum.de/thema/t.73801/</link><guid>https://www.feuerwerk-forum.de/thema/t.73801/</guid><dc:creator>User</dc:creator><content:encoded><![CDATA[Der neue Lidl Prospekt ist da, mit Funke und Argento.]]></content:encoded>",
        "Lidl Feuerwerk Prospekt 2026/27 ist online</title><pubDate>Tue, 01 Dec 2026 19:00:00 +0000</pubDate><link>https://www.feuerwerk-forum.de/thema/t.73801/</link><guid>https://www.feuerwerk-forum.de/thema/t.73801/</guid><dc:creator>User</dc:creator><content:encoded><![CDATA[Der neue Lidl Prospekt ist da, mit Funke und Argento.]]></content:encoded><slash:comments>80</slash:comments>"), hage_replies=183)
    http.routes[FEED_URL] = feed5
    s5 = mk().run()
    upd = [n for n in provider.sent if n.kind == "update"]
    assert s5.updated_items >= 1 and len(upd) == 1 and "UPDATE" in upd[0].title and "+80 neue Antworten" in upd[0].message
    # ---- Persistenz: neue DB-Verbindung sieht denselben Stand
    path = db.path
    db.close()
    db2 = Database(path)
    assert db2.count_items() == 9 and db2.conn.execute("select count(*) from notifications").fetchone()[0] == len(provider.sent)
    db2.close()


def test_new_thread_vs_revived_old_thread(db, cfg):
    cfg2, clock, http, prov, ai, mk = _setup(db, cfg, _feed(), None)
    mk().run()                                     # Baseline: max Thread-ID = 73768
    clock.advance(minutes=15)
    old = _item_xml(50001, "Alter Thread wieder aktiv", "Neuheiten", 5)
    new = _item_xml(73900, "Brandneuer Thread", "Hallo", 0)
    http.routes[FEED_URL] = _feed(old + new)
    mk().run()
    import json
    flags = lambda tid: json.loads(db.conn.execute("select flags from items where external_id=?", (tid,)).fetchone()[0])  # noqa: E731
    assert flags("73900")["new_thread"] and not flags("73900")["revived"]
    assert flags("50001")["revived"] and not flags("50001")["new_thread"]


def test_reply_and_edit_detection(db, cfg):
    cfg2, clock, http, prov, ai, mk = _setup(db, cfg, _feed(), None)
    mk().run()
    clock.advance(minutes=15)
    http.routes[FEED_URL] = _feed(hage_replies=130)
    s = mk().run()
    row = db.conn.execute("select * from items where external_id='73673'").fetchone()
    assert s.updated_items == 1 and row["reply_count"] == 130
    snaps = db.conn.execute("select count(*) from snapshots where item_id=?", (row["id"],)).fetchone()[0]
    assert snaps == 2                               # Basis + Änderung
    clock.advance(minutes=15)
    http.routes[FEED_URL] = _feed(hage_replies=130).replace("Gerade eben hat", "BEARBEITET: Gerade eben hat")
    mk().run()
    row = db.conn.execute("select * from items where external_id='73673'").fetchone()
    assert "BEARBEITET" in row["text"]              # inhaltliche Änderung erkannt (Hash)


def test_works_without_ai_and_ai_outage_does_not_block_notifications(db, cfg):
    for client in (None, FakeAIClient(garbage=True)):
        dbx = Database(db.path.parent / f"x{id(client)}.sqlite")
        cfg2, clock, http, prov, ai, mk = _setup(dbx, cfg, _feed(), client)
        mk().run()
        clock.advance(minutes=15)
        http.routes[FEED_URL] = _feed(_item_xml(73801, "Lidl Feuerwerk Prospekt 2026/27 ist online", "Prospekt von Lidl", 0))
        mk().run()
        assert any("Lidl" in n.title for n in prov[0].sent), "Deterministischer Fallback muss trotzdem benachrichtigen"
        assert "ohne KI" in prov[0].sent[0].message
        dbx.close()


def test_source_failure_is_isolated(db, cfg):
    srcs = [Source(id="broken", name="Kaputt", type="rss", url="https://down.example/feed", priority=3, interval_minutes=10),
            Source(id="forum_all", name="Forum", type="forum_rss", url=FEED_URL, family="feuerwerk-forum", priority=4, interval_minutes=10)]
    cfg2 = AppConfig(settings=cfg.settings, sources=srcs, keywords=cfg.keywords, env=cfg.env)
    clock = Clock()
    http = FakeHttp({FEED_URL: _feed()})      # 'down.example' -> 404
    prov = FakeProvider()
    pipe = Pipeline(cfg2, db, http, NotificationManager([prov]), AIAnalyzer(db, cfg.settings.ai, None), now_fn=clock)
    s = pipe.run()
    assert s.baseline_items == 6 and any("broken" in f for f in s.failed)       # Forum lief trotz defekter Quelle
    st = db.get_source_state("broken")
    assert st["consecutive_failures"] == 1
    # Exponentielles Backoff: nach 10 Minuten ist die defekte Quelle noch NICHT wieder fällig
    clock.advance(minutes=10)
    assert not Pipeline(cfg2, db, http, NotificationManager([prov]), AIAnalyzer(db, cfg.settings.ai, None), now_fn=clock)._due(srcs[0], clock())
    # Nie funktionierende Quelle -> KEIN Push-Alarm (nur Tagesbericht)
    db.update_source_state("broken", consecutive_failures=7, last_error="HTTP 404")
    pipe0 = Pipeline(cfg2, db, http, NotificationManager([prov]), AIAnalyzer(db, cfg.settings.ai, None), now_fn=clock)
    pipe0._health_alerts(clock())
    assert not any("dauerhaft gestört" in n.title for n in prov.sent)
    assert "broken" in build_digest(db, cfg, clock(), 24)[0] and "lief noch nie" in build_digest(db, cfg, clock(), 24)[0]
    # Ausgefallene (zuvor funktionierende) Quelle -> genau EIN Systemhinweis pro 24 h
    db.update_source_state("broken", last_success_at="2026-12-01T10:00:00+00:00")
    clock.advance(minutes=60)
    pipe2 = Pipeline(cfg2, db, http, NotificationManager([prov]), AIAnalyzer(db, cfg.settings.ai, None), now_fn=clock)
    pipe2._health_alerts(clock())
    pipe2._health_alerts(clock())
    assert sum("dauerhaft gestört" in n.title for n in prov.sent) == 1


def test_caps_limit_notification_spam(db, cfg):
    cfg.settings.notifications["max_pushes_per_run"] = 2
    cfg2, clock, http, prov, ai, mk = _setup(db, cfg, _feed(), None)
    mk().run()
    clock.advance(minutes=15)
    many = "".join(_item_xml(74000 + i, f"Funke Neuheiten {i} Katalog Prospekt", "Funke Neuheiten Prospekt Lidl", 0) for i in range(6))
    http.routes[FEED_URL] = _feed(many)
    s = mk().run()
    pushes = [n for n in prov[0].sent if n.kind in ("new", "update")]
    assert len(pushes) == 2 and any("weitere wichtige Funde" in n.title for n in prov[0].sent)
    cfg.settings.notifications["max_pushes_per_run"] = 5


def test_notification_failure_keeps_item_pending_for_retry(db, cfg):
    bad = FakeProvider(fail=True)
    cfg2, clock, http, prov, ai, mk = _setup(db, cfg, _feed(), None, providers=[bad])
    mk().run()
    clock.advance(minutes=15)
    http.routes[FEED_URL] = _feed(_item_xml(73801, "Lidl Feuerwerk Prospekt 2026/27", "Lidl Prospekt", 0))
    s = mk().run()
    assert s.notify_failed >= 1 and db.conn.execute("select notif_status from items where external_id='73801'").fetchone()[0] == "pending"
    bad.fail = False                                # Provider wieder da -> nächster Lauf liefert nach
    clock.advance(minutes=15)
    mk().run()
    assert any("Lidl" in n.title for n in bad.sent)


def test_digest_honest_when_empty_and_filled(db, cfg):
    clock = Clock()
    text, meta = build_digest(db, cfg, clock(), 24)
    assert "Keine wichtigen Entwicklungen" in text and meta["top"] == 0 and "MESC DAILY PYRO INTELLIGENCE" in text
    cfg2, clock, http, prov, ai, mk = _setup(db, cfg, _feed(), FakeAIClient())
    mk().run()
    clock.advance(minutes=15)
    http.routes[FEED_URL] = _feed(_item_xml(73801, "Lidl Feuerwerk Prospekt 2026/27 ist online", "Lidl Prospekt mit Funke", 0))
    mk().run()
    text, meta = build_digest(db, cfg, clock(), 24)
    assert meta["top"] >= 1 and "Lidl Feuerwerk Prospekt" in text and "## Neue Prospekte & Kataloge" in text and "https://www.feuerwerk-forum.de/thema/t.73801/" in text
    # Versand: nur einmal pro Tag und erst ab der konfigurierten Stunde (08:00 Berlin = 07:00 UTC im Dezember)
    notifier = NotificationManager([FakeProvider()])
    clock.t = clock.t.replace(hour=5)
    assert maybe_send_digest(db, cfg, notifier, clock(), send=True) is None
    clock.t = clock.t.replace(hour=8)
    assert maybe_send_digest(db, cfg, notifier, clock(), send=True) is not None
    assert maybe_send_digest(db, cfg, notifier, clock(), send=True) is None
    assert sum(n.kind == "digest" for n in notifier.providers[0].sent) == 1
