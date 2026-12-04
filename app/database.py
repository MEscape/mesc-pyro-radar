"""SQLite-Persistenz mit Migrationen, Integritätsprüfung und Transaktionen."""
from __future__ import annotations

import json
import logging
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from app.utils.helpers import to_iso, utcnow

log = logging.getLogger("radar.db")

MIGRATIONS: list[str] = [
    # v1 - Basisschema
    """
    CREATE TABLE items (
        id TEXT PRIMARY KEY,
        source_id TEXT NOT NULL, source_name TEXT NOT NULL, source_category TEXT DEFAULT '',
        family TEXT NOT NULL, kind TEXT DEFAULT 'article',
        url TEXT NOT NULL, canonical_url TEXT NOT NULL, external_id TEXT NOT NULL,
        title TEXT NOT NULL, author TEXT,
        published_at TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, last_updated_at TEXT NOT NULL,
        text TEXT DEFAULT '', content_hash TEXT NOT NULL,
        categories TEXT DEFAULT '[]',
        ai_summary TEXT DEFAULT '', relevance_score INTEGER DEFAULT 0, hype_score INTEGER DEFAULT 0,
        priority_score INTEGER DEFAULT 0, hype_basis TEXT DEFAULT '',
        confidence TEXT DEFAULT 'unclear', opportunity TEXT DEFAULT '', video_titles TEXT DEFAULT '[]',
        urgency TEXT DEFAULT 'low', ai_model TEXT DEFAULT '',
        notif_status TEXT DEFAULT 'pending',
        reply_count INTEGER, view_count INTEGER, reply_count_notified INTEGER DEFAULT 0,
        topic_key TEXT DEFAULT '', flags TEXT DEFAULT '{}', analysis TEXT DEFAULT '{}',
        UNIQUE (family, external_id)
    );
    CREATE INDEX idx_items_seen ON items(first_seen_at);
    CREATE INDEX idx_items_updated ON items(last_updated_at);
    CREATE INDEX idx_items_family ON items(family);
    CREATE TABLE snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT NOT NULL, ts TEXT NOT NULL,
        reply_count INTEGER, view_count INTEGER, content_hash TEXT,
        FOREIGN KEY(item_id) REFERENCES items(id) ON DELETE CASCADE
    );
    CREATE INDEX idx_snap_item_ts ON snapshots(item_id, ts);
    CREATE TABLE notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT, kind TEXT NOT NULL, level TEXT,
        sent_at TEXT NOT NULL, providers TEXT DEFAULT '', score INTEGER, reply_count INTEGER
    );
    CREATE INDEX idx_notif_item ON notifications(item_id, kind, sent_at);
    CREATE TABLE source_state (
        source_id TEXT PRIMARY KEY, last_polled_at TEXT, last_success_at TEXT,
        consecutive_failures INTEGER DEFAULT 0, last_error TEXT, etag TEXT, last_modified TEXT,
        baseline_done INTEGER DEFAULT 0, blocked_until TEXT, page_hash TEXT
    );
    CREATE TABLE ai_cache (key TEXT PRIMARY KEY, result TEXT NOT NULL, model TEXT, created_at TEXT NOT NULL);
    CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE learned_keywords (term TEXT PRIMARY KEY, hits INTEGER DEFAULT 1, status TEXT DEFAULT 'candidate', first_seen TEXT);
    CREATE TABLE resolved_channels (source_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, title TEXT, resolved_at TEXT);
    """,
    # v2 - Quellen-Statistik + Produkt-Tracking (Cross-Source-Erkennung auf Produktebene)
    """
    ALTER TABLE source_state ADD COLUMN total_checks INTEGER DEFAULT 0;
    ALTER TABLE source_state ADD COLUMN total_errors INTEGER DEFAULT 0;
    ALTER TABLE source_state ADD COLUMN items_discovered INTEGER DEFAULT 0;
    ALTER TABLE source_state ADD COLUMN avg_response_ms REAL DEFAULT 0;
    CREATE TABLE products (
        product_id TEXT PRIMARY KEY, canonical_name TEXT NOT NULL, brand TEXT NOT NULL,
        article_number TEXT DEFAULT '', first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, mention_count INTEGER DEFAULT 1
    );
    CREATE TABLE product_mentions (
        product_id TEXT NOT NULL, item_id TEXT NOT NULL, family TEXT NOT NULL, confidence REAL NOT NULL,
        PRIMARY KEY (product_id, item_id)
    );
    CREATE INDEX idx_pm_product ON product_mentions(product_id);
    """,
    # v3 - Video-Chancen-Score je Fund
    """
    ALTER TABLE items ADD COLUMN video_score INTEGER DEFAULT 0;
    CREATE INDEX idx_items_video ON items(video_score);
    """,
    # v4 - Lauf-Protokoll (Betriebsüberwachung: Lücken zwischen Läufen sichtbar machen)
    """
    CREATE TABLE runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL, trigger TEXT, cycles INTEGER DEFAULT 1,
        polled INTEGER DEFAULT 0, new_items INTEGER DEFAULT 0, notified INTEGER DEFAULT 0
    );
    CREATE INDEX idx_runs_started ON runs(started_at);
    """,
]


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.recovered = False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = self._open()
        self.migrate()

    # -- Verbindung / Recovery ------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=DELETE")   # eine einzige Datei -> einfach zu cachen
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    def _open(self) -> sqlite3.Connection:
        try:
            conn = self._connect()
            ok = conn.execute("PRAGMA quick_check").fetchone()[0]
            if ok != "ok":
                raise sqlite3.DatabaseError(f"quick_check: {ok}")
            return conn
        except sqlite3.DatabaseError as exc:
            log.error("Datenbank beschädigt (%s) – lege neue an, alte als .corrupt gesichert", exc)
            try:
                conn.close()  # type: ignore[name-defined]
            except Exception:
                pass
            if self.path.exists():
                shutil.move(str(self.path), str(self.path) + f".corrupt-{int(utcnow().timestamp())}")
            self.recovered = True
            return self._connect()

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    def migrate(self) -> None:
        self.conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
        row = self.conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
        current = row[0] or 0
        for i, sql in enumerate(MIGRATIONS[current:], start=current + 1):
            log.info("Datenbank-Migration v%d", i)
            with self.tx() as c:
                for stmt in [s for s in sql.split(";\n") if s.strip()]:
                    c.execute(stmt)
                c.execute("INSERT INTO schema_version(version) VALUES (?)", (i,))

    # -- KV -------------------------------------------------------------------------
    def kv_get(self, key: str, default: str | None = None) -> str | None:
        r = self.conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return r[0] if r else default

    def kv_set(self, key: str, value: str) -> None:
        self.conn.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def kv_incr(self, key: str, by: int = 1) -> int:
        v = int(self.kv_get(key, "0") or 0) + by
        self.kv_set(key, str(v))
        return v

    # -- Items ----------------------------------------------------------------------
    def get_item(self, item_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()

    def insert_item(self, **f: Any) -> None:
        cols = ",".join(f)
        self.conn.execute(f"INSERT INTO items({cols}) VALUES({','.join('?' * len(f))})", tuple(f.values()))

    def update_item(self, item_id: str, **f: Any) -> None:
        if not f:
            return
        sets = ",".join(f"{k}=?" for k in f)
        self.conn.execute(f"UPDATE items SET {sets} WHERE id=?", (*f.values(), item_id))

    def max_numeric_id(self, family: str) -> int:
        r = self.conn.execute(
            "SELECT MAX(CAST(external_id AS INTEGER)) FROM items WHERE family=? AND external_id GLOB '[0-9]*'", (family,)
        ).fetchone()
        return int(r[0] or 0)

    def count_items(self, family: str | None = None) -> int:
        if family:
            return self.conn.execute("SELECT COUNT(*) FROM items WHERE family=?", (family,)).fetchone()[0]
        return self.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]

    def recent_items(self, since: datetime, exclude_id: str | None = None, limit: int = 500) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM items WHERE last_updated_at>=? AND id!=? ORDER BY last_updated_at DESC LIMIT ?",
            (to_iso(since), exclude_id or "", limit),
        ).fetchall()

    # -- Snapshots ------------------------------------------------------------------
    def add_snapshot(self, item_id: str, ts: datetime, reply_count: int | None, view_count: int | None, content_hash: str | None) -> None:
        self.conn.execute(
            "INSERT INTO snapshots(item_id,ts,reply_count,view_count,content_hash) VALUES(?,?,?,?,?)",
            (item_id, to_iso(ts), reply_count, view_count, content_hash),
        )

    def snapshots_since(self, item_id: str, since: datetime) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM snapshots WHERE item_id=? AND ts>=? ORDER BY ts ASC", (item_id, to_iso(since))
        ).fetchall()

    def last_snapshot(self, item_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM snapshots WHERE item_id=? ORDER BY ts DESC LIMIT 1", (item_id,)).fetchone()

    # -- Lauf-Protokoll ------------------------------------------------------------------
    def last_run_start(self) -> datetime | None:
        from app.utils.helpers import from_iso
        r = self.conn.execute("SELECT started_at FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
        return from_iso(r[0]) if r else None

    def record_run(self, started: datetime, trigger: str, cycles: int, polled: int, new_items: int, notified: int) -> None:
        self.conn.execute("INSERT INTO runs(started_at,trigger,cycles,polled,new_items,notified) VALUES(?,?,?,?,?,?)",
                          (to_iso(started), trigger, cycles, polled, new_items, notified))

    def run_stats(self, since: datetime) -> dict:
        from app.utils.helpers import from_iso
        rows = self.conn.execute("SELECT started_at, trigger FROM runs WHERE started_at>=? ORDER BY started_at", (to_iso(since),)).fetchall()
        ts = [from_iso(r[0]) for r in rows]
        gaps = [(b - a).total_seconds() / 60 for a, b in zip(ts, ts[1:])]
        by: dict[str, int] = {}
        for r in rows:
            by[r[1] or "?"] = by.get(r[1] or "?", 0) + 1
        return {"runs": len(rows), "max_gap_min": max(gaps) if gaps else 0.0, "triggers": by}

    # -- Quellenzustand -------------------------------------------------------------
    def get_source_state(self, source_id: str) -> sqlite3.Row:
        r = self.conn.execute("SELECT * FROM source_state WHERE source_id=?", (source_id,)).fetchone()
        if r is None:
            self.conn.execute("INSERT INTO source_state(source_id) VALUES(?)", (source_id,))
            r = self.conn.execute("SELECT * FROM source_state WHERE source_id=?", (source_id,)).fetchone()
        return r

    def update_source_state(self, source_id: str, **f: Any) -> None:
        self.get_source_state(source_id)
        sets = ",".join(f"{k}=?" for k in f)
        self.conn.execute(f"UPDATE source_state SET {sets} WHERE source_id=?", (*f.values(), source_id))

    def record_source_run(self, source_id: str, ok: bool, elapsed_ms: float, discovered: int) -> None:
        st = self.get_source_state(source_id)
        n = (st["total_checks"] or 0) + 1
        avg = (((st["avg_response_ms"] or 0.0) * (n - 1)) + elapsed_ms) / n if elapsed_ms else (st["avg_response_ms"] or 0.0)
        self.update_source_state(source_id, total_checks=n, total_errors=(st["total_errors"] or 0) + (0 if ok else 1),
                                 items_discovered=(st["items_discovered"] or 0) + discovered, avg_response_ms=round(avg, 1))

    # -- Produkte ---------------------------------------------------------------------
    def record_product_mention(self, prod: dict, item_id: str, family: str, at: datetime | None = None) -> tuple[int, bool]:
        """Speichert eine Produkt-Erwähnung. Rückgabe: (Anzahl verschiedener Quellen-Familien, Produkt erstmals gesehen?)"""
        now = to_iso(at or utcnow())
        existed = self.conn.execute("SELECT 1 FROM products WHERE product_id=?", (prod["product_id"],)).fetchone() is not None
        cur = self.conn.execute("INSERT OR IGNORE INTO product_mentions(product_id,item_id,family,confidence) VALUES(?,?,?,?)",
                                (prod["product_id"], item_id, family, prod["confidence"]))
        if existed:
            if cur.rowcount:
                self.conn.execute("UPDATE products SET last_seen_at=?, mention_count=mention_count+1 WHERE product_id=?", (now, prod["product_id"]))
        else:
            self.conn.execute("INSERT INTO products(product_id,canonical_name,brand,article_number,first_seen_at,last_seen_at) VALUES(?,?,?,?,?,?)",
                              (prod["product_id"], prod["canonical_name"], prod["brand"], prod.get("article_number", ""), now, now))
        n = self.conn.execute("SELECT COUNT(DISTINCT family) FROM product_mentions WHERE product_id=?", (prod["product_id"],)).fetchone()[0]
        return int(n), not existed

    # -- Benachrichtigungen ---------------------------------------------------------
    def record_notification(self, item_id: str | None, kind: str, level: str, providers: list[str], score: int | None,
                            reply_count: int | None, at: datetime | None = None) -> None:
        self.conn.execute(
            "INSERT INTO notifications(item_id,kind,level,sent_at,providers,score,reply_count) VALUES(?,?,?,?,?,?,?)",
            (item_id, kind, level, to_iso(at or utcnow()), ",".join(providers), score, reply_count),
        )

    def pushes_since(self, since: datetime, kinds: tuple[str, ...] = ("new", "update")) -> int:
        q = ",".join("?" * len(kinds))
        return self.conn.execute(
            f"SELECT COUNT(*) FROM notifications WHERE sent_at>=? AND kind IN ({q})", (to_iso(since), *kinds)
        ).fetchone()[0]

    def last_notification(self, item_id: str, kind: str | None = None) -> sqlite3.Row | None:
        if kind:
            return self.conn.execute(
                "SELECT * FROM notifications WHERE item_id=? AND kind=? ORDER BY sent_at DESC LIMIT 1", (item_id, kind)).fetchone()
        return self.conn.execute("SELECT * FROM notifications WHERE item_id=? ORDER BY sent_at DESC LIMIT 1", (item_id,)).fetchone()

    # -- KI-Cache -------------------------------------------------------------------
    def ai_cache_get(self, key: str) -> dict | None:
        r = self.conn.execute("SELECT result FROM ai_cache WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else None

    def ai_cache_put(self, key: str, result: dict, model: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO ai_cache(key,result,model,created_at) VALUES(?,?,?,?)",
            (key, json.dumps(result, ensure_ascii=False), model, to_iso(utcnow())),
        )

    # -- Gelernte Keywords ----------------------------------------------------------
    def bump_keyword(self, term: str, promote_at: int = 3) -> None:
        now = to_iso(utcnow())
        self.conn.execute(
            "INSERT INTO learned_keywords(term,hits,first_seen) VALUES(?,1,?) ON CONFLICT(term) DO UPDATE SET hits=hits+1", (term, now))
        self.conn.execute("UPDATE learned_keywords SET status='active' WHERE term=? AND hits>=? AND status='candidate'", (term, promote_at))

    def active_keywords(self, limit: int = 200) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT term FROM learned_keywords WHERE status='active' ORDER BY hits DESC LIMIT ?", (limit,))]

    # -- Wartung --------------------------------------------------------------------
    def prune(self, retention_days: int) -> None:
        cutoff = to_iso(utcnow() - timedelta(days=retention_days))
        with self.tx() as c:
            c.execute("DELETE FROM snapshots WHERE ts<?", (to_iso(utcnow() - timedelta(days=min(retention_days, 30))),))
            c.execute("UPDATE items SET text='' WHERE last_updated_at<? AND text!=''", (cutoff,))
            c.execute("DELETE FROM ai_cache WHERE created_at<?", (cutoff,))
            c.execute("DELETE FROM learned_keywords WHERE status='candidate' AND first_seen<?", (cutoff,))
