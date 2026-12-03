"""Checkpoint SQLite WAL and build compressed sieu_web_app.db.gz for Firebase Storage."""

import gzip
import os
import shutil
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings  # noqa: E402


def build_compressed_db() -> Path:
    db_path = Path(settings.DB_PATH)
    gz_path = db_path.parent / "sieu_web_app.db.gz"
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    conn.close()
    with open(db_path, "rb") as fi, gzip.open(gz_path, "wb", compresslevel=6) as fo:
        shutil.copyfileobj(fi, fo)
    size_mb = round(os.path.getsize(gz_path) / 1048576, 2)
    print(f"OK: Da tao {gz_path} ({size_mb} MB) — san sang upload len Firebase Storage.")
    return gz_path


if __name__ == "__main__":
    build_compressed_db()
