"""Content-linked bilingual FTS5, including full-width segment text."""

import json
import re
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

from pv1920 import paths
from pv1920.embed.build import SEGMENTS, fingerprint, segment_texts

BUILD = paths.ROOT / "data/build/search"


def run() -> dict:
    start = time.perf_counter()
    with sqlite3.connect(paths.DB, timeout=60) as db:
        db.executescript(Path(__file__).with_name("schema.sql").read_text())
        # Delete FTS entries while their old external content still exists.
        for lang in ("fr", "en"):
            db.execute(f"INSERT INTO seg_fts_{lang}(seg_fts_{lang}) VALUES ('delete-all')")
        db.execute("DELETE FROM search_text")
        counts = {"fr": 0, "en": 0}
        for rowid, sid, fr, en, full in db.execute(
            "SELECT rowid,id,fr_text,en_text,full_text FROM segment"
        ).fetchall():
            text = {"fr": [], "en": []}
            for lang, value in segment_texts({"fr_text": fr, "en_text": en, "full_text": full}):
                text[lang].append(value)
            texts = {lang: "\n".join(text[lang]) for lang in ("fr", "en")}
            db.execute(
                "INSERT INTO search_text(rowid,id,fr_text,en_text) VALUES (?,?,?,?)",
                (rowid, sid, texts["fr"], texts["en"]),
            )
            for lang in ("fr", "en"):
                if texts[lang]:
                    counts[lang] += 1
                db.execute(
                    f"INSERT INTO seg_fts_{lang}(rowid,{lang}_text) VALUES (?,?)", (rowid, texts[lang])
                )
        segments = db.execute("SELECT COUNT(*) FROM search_text").fetchone()[0]
    summary = {
        "segments": segments,
        "counts": counts,
        "inputs": [fingerprint(SEGMENTS)],
        "seconds": time.perf_counter() - start,
        "built_utc": datetime.now(UTC).isoformat(),
    }
    BUILD.mkdir(parents=True, exist_ok=True)
    (BUILD / "prov.json").write_text(json.dumps(summary, indent=2))
    return summary


def expression(query: str) -> str:
    """Literal user terms ORed for recall; explicit double quotes retain phrase semantics.

    Raw FTS syntax is deliberately not accepted: punctuation, operators, and malformed
    quotes must not turn an ordinary query into a SQLite syntax error.
    """
    terms = []
    for match in re.finditer(r'"([^"]+)"|([^\W_]+)', query, flags=re.UNICODE):
        value = match.group(1) or match.group(2)
        if value.strip():
            terms.append('"' + value.replace('"', '""') + '"')
    # Quoted expressions are hard lexical constraints, including with surrounding terms.
    joiner = " AND " if '"' in query else " OR "
    return joiner.join(terms)


def filter_sql(filters: dict | None, alias="s") -> tuple[str, list]:
    filters = filters or {}
    clauses, params = [], []
    meeting = filters.get("m", filters.get("meeting"))
    if meeting not in (None, ""):
        if isinstance(meeting, (tuple, list)) and len(meeting) == 2:
            lower, upper = map(int, meeting)
        else:
            value = str(meeting)
            if not re.fullmatch(r"\d+(?:-\d+)?", value):
                raise ValueError("meeting must be a number or an inclusive range, e.g. 11-15")
            parts = value.split("-")
            lower, upper = int(parts[0]), int(parts[-1])
        if lower > upper or lower < 1:
            raise ValueError("invalid meeting range")
        clauses.append(f"{alias}.meeting BETWEEN ? AND ?")
        params.extend((lower, upper))
    doc = filters.get("doc")
    if doc:
        # Annex IDs such as S1 may also be used as the document scope.
        clauses.append(f"({alias}.doc=? OR {alias}.annex_id=?)")
        params.extend((str(doc), str(doc)))
    return "".join(f" AND {clause}" for clause in clauses), params


def lexical(db: sqlite3.Connection, query: str, lang: str, filters: dict | None = None, limit=200):
    match = expression(query)
    if not match:
        return []
    suffix, params = filter_sql(filters)
    table = f"seg_fts_{lang}"
    # Escape first, then add the only permitted markup. FTS sentinels cannot inject HTML.
    return db.execute(
        f"SELECT s.id, bm25({table}) AS score, "
        f"snippet({table},0,char(1),char(2),' … ',40) AS snippet "
        f"FROM {table} JOIN search_text t ON t.rowid={table}.rowid JOIN segment s ON s.id=t.id "
        f"WHERE {table} MATCH ? {suffix} ORDER BY score,s.ord LIMIT ?",
        [match, *params, limit],
    ).fetchall()
