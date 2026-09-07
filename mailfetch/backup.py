"""mail.db'nin tutarlı, sıkıştırılmış bir kopyasını başka bir klasöre yazar.

WAL modunda açık bir SQLite dosyasını doğrudan kopyalamak (`shutil.copy`)
bozuk bir anlık görüntü üretebilir — sqlite3'ün kendi `backup()` API'si
(`.backup`) açık bağlantıyla bile tutarlı bir kopya garanti eder, bu yüzden
o kullanılıyor."""

from __future__ import annotations

import gzip
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path


def backup_db(db_path: Path, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_dir / f"mail-{datetime.now():%Y%m%d-%H%M%S}.db"

    src = sqlite3.connect(str(db_path))
    try:
        dst = sqlite3.connect(str(tmp_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()

    gz_path = tmp_path.with_suffix(".db.gz")
    with open(tmp_path, "rb") as f_in, gzip.open(gz_path, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)
    tmp_path.unlink()
    return gz_path
