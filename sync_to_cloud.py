"""Push local SQLite Gold & Master tables to Turso Cloud SQLite (libSQL) via HTTP v2."""

import os
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings  # noqa: E402
from app.db.turso_adapter import TursoConnection, _encode_arg  # noqa: E402


def sync_local_to_turso() -> None:
    url = os.getenv("TURSO_DATABASE_URL", "").strip()
    token = os.getenv("TURSO_AUTH_TOKEN", "").strip()
    if not url or not token:
        print("ERROR: Thieu TURSO_DATABASE_URL hoac TURSO_AUTH_TOKEN trong .env")
        sys.exit(1)

    local = sqlite3.connect(settings.DB_PATH, timeout=30.0)
    local.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    cloud = TursoConnection(url, token, timeout=60.0)

    tables = [
        r[0]
        for r in local.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    print(f"Found {len(tables)} tables in {settings.DB_PATH}")

    for tbl in tables:
        ddl_row = local.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
        ).fetchone()
        if not ddl_row or not ddl_row[0]:
            continue
        ddl = ddl_row[0].replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1)
        cloud.execute(ddl)

        cols_info = local.execute(f"PRAGMA table_info({tbl})").fetchall()
        cols = [c[1] for c in cols_info]
        rows = local.execute(f"SELECT * FROM {tbl}").fetchall()
        cloud.execute(f"DELETE FROM {tbl}")
        if rows:
            placeholders = ",".join("?" for _ in cols)
            col_list = ",".join(f'"{c}"' for c in cols)
            sql = f'INSERT INTO "{tbl}" ({col_list}) VALUES ({placeholders})'
            batch_size = 200
            for idx in range(0, len(rows), batch_size):
                chunk = rows[idx : idx + batch_size]
                stmts = [{"sql": sql, "args": [_encode_arg(v) for v in row]} for row in chunk]
                cloud._pipeline(stmts)
        print(f"  Synced {tbl}: {len(rows)} rows")

    # Sync indexes
    idxs = local.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
    ).fetchall()
    for (idx_sql,) in idxs:
        s = idx_sql.replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1).replace(
            "CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ", 1
        )
        try:
            cloud.execute(s)
        except Exception as exc:
            print(f"  Index skip: {exc}")

    local.close()
    print("DONE: Dong bo toan bo du lieu len Turso Cloud thanh cong!")


if __name__ == "__main__":
    sync_local_to_turso()
