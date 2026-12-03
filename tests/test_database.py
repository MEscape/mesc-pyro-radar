import sqlite3
from datetime import timedelta

import pytest

from app.database import MIGRATIONS, Database
from app.utils.helpers import to_iso, utcnow


def test_init_is_idempotent_and_versioned(tmp_path):
    p = tmp_path / "a.sqlite"
    Database(p).close()
    d = Database(p)       # zweites Öffnen darf nicht erneut migrieren
    assert d.conn.execute("select count(*) from schema_version").fetchone()[0] == len(MIGRATIONS)
    d.close()


def test_persistence_across_reopen(tmp_path):
    p = tmp_path / "b.sqlite"
    d = Database(p)
    d.kv_set("k", "v")
    d.close()
    d2 = Database(p)
    assert d2.kv_get("k") == "v"
    d2.close()


def test_transaction_rollback_on_error(db):
    with pytest.raises(RuntimeError):
        with db.tx():
            db.kv_set("a", "1")
            raise RuntimeError("abgebrochen")
    assert db.kv_get("a") is None                     # unterbrochener Lauf hinterlässt keinen Halbzustand


def test_unique_family_external_id(db):
    kw = dict(source_id="s", source_name="S", family="f", url="u", canonical_url="u", external_id="1", title="t",
              first_seen_at="x", last_seen_at="x", last_updated_at="x", content_hash="h")
    db.insert_item(id="a", **kw)
    with pytest.raises(sqlite3.IntegrityError):
        db.insert_item(id="b", **kw)


def test_corrupt_db_is_recovered_not_fatal(tmp_path):
    p = tmp_path / "c.sqlite"
    p.write_bytes(b"\x00garbage" * 200)
    d = Database(p)
    assert d.recovered and d.count_items() == 0 and list(tmp_path.glob("c.sqlite.corrupt-*"))
    d.close()


def test_prune_and_keywords(db):
    old = to_iso(utcnow() - timedelta(days=90))
    db.insert_item(id="o", source_id="s", source_name="S", family="f", url="u", canonical_url="u", external_id="9", title="t",
                   first_seen_at=old, last_seen_at=old, last_updated_at=old, content_hash="h", text="langer text")
    db.add_snapshot("o", utcnow() - timedelta(days=45), 1, 1, "h")
    db.prune(60)
    assert db.get_item("o")["text"] == "" and db.conn.execute("select count(*) from snapshots").fetchone()[0] == 0
    for _ in range(3):
        db.bump_keyword("Fan Box")
    assert db.active_keywords() == ["Fan Box"]
