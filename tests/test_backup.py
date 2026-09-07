"""backup.backup_db: SQLite backup API kullanılarak tutarlı, sıkıştırılmış
bir kopya üretilmesi."""
from __future__ import annotations

import gzip
import sqlite3

from mailfetch.backup import backup_db


def test_backup_db_produces_gzipped_copy_with_same_content(tmp_path):
    db_path = tmp_path / "mail.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE t (x TEXT)")
    conn.execute("INSERT INTO t VALUES ('merhaba')")
    conn.commit()
    conn.close()

    dest_dir = tmp_path / "yedek"
    gz_path = backup_db(db_path, dest_dir)

    assert gz_path.exists()
    assert gz_path.suffix == ".gz"
    with gzip.open(gz_path, "rb") as f:
        raw = f.read()
    restored = tmp_path / "restored.db"
    restored.write_bytes(raw)
    conn2 = sqlite3.connect(str(restored))
    assert conn2.execute("SELECT x FROM t").fetchone()[0] == "merhaba"
    conn2.close()


def test_backup_db_creates_dest_dir_if_missing(tmp_path):
    db_path = tmp_path / "mail.db"
    sqlite3.connect(str(db_path)).close()

    dest_dir = tmp_path / "nested" / "backup-dir"
    gz_path = backup_db(db_path, dest_dir)

    assert gz_path.parent == dest_dir
