"""Content-addressed response cache. Errors from a transport are never cached."""

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from . import config


def timestamp() -> str:
    return datetime.now(UTC).isoformat()


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha(value: str | bytes) -> str:
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def cache_key(
    engine: str, model: str, prompt_sha: str, input_sha: str, schema_sha: str, pass_number: int
) -> str:
    return sha(dumps([engine, model, prompt_sha, input_sha, schema_sha, pass_number]))


class Cache:
    def __init__(self, path: Path | None = None):
        self.path = path or config.BUILD_DIR / "cache.sqlite"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS response (
                key TEXT PRIMARY KEY, raw_json TEXT NOT NULL, usage TEXT NOT NULL,
                created_at TEXT NOT NULL, accessed_at TEXT NOT NULL)""")

    def get(self, key: str) -> dict | None:
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute(
                "SELECT raw_json, usage, created_at FROM response WHERE key=?", (key,)
            ).fetchone()
            if row is None:
                return None
            db.execute("UPDATE response SET accessed_at=? WHERE key=?", (timestamp(), key))
            return {"raw_json": row[0], "usage": json.loads(row[1]), "created_at": row[2]}

    def put(self, key: str, raw_json: str, usage: dict | None = None) -> None:
        now = timestamp()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO response VALUES (?, ?, ?, ?, ?)",
                (key, raw_json, dumps(usage or {}), now, now),
            )
