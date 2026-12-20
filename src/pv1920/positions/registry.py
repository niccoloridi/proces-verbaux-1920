"""Load the reviewed propositions registry into SQLite and give each meeting its coding slice.

Registry: data/curated/propositions.jsonl (reviewed) — falls back to propositions.draft.jsonl (Terra consolidation)
so the pipeline can run before sign-off; the table records which file was used.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from pv1920 import paths

REVIEWED = paths.CURATED / "propositions.jsonl"
DRAFT = paths.CURATED / "propositions.draft.jsonl"

SCHEMA = """
CREATE TABLE IF NOT EXISTS proposition(
  id TEXT PRIMARY KEY, issue_id TEXT, text_en TEXT, text_fr TEXT, lane TEXT, parent TEXT, rivals TEXT,
  article_ref TEXT, first_meeting INTEGER, last_meeting INTEGER, status TEXT, origins TEXT, members TEXT,
  addressed_in TEXT, sources TEXT, registry_file TEXT);
CREATE INDEX IF NOT EXISTS proposition_issue ON proposition(issue_id);
"""


def registry_file() -> Path:
    return REVIEWED if REVIEWED.exists() else DRAFT


def load_registry() -> list[dict]:
    f = registry_file()
    return [json.loads(x) for x in f.read_text().splitlines() if x.strip()] if f.exists() else []


def load_into_db(db: Path | None = None) -> dict:
    rows = load_registry()
    f = registry_file()
    with closing(sqlite3.connect(db or paths.DB)) as con:
        con.executescript(SCHEMA)
        con.execute("DELETE FROM proposition")
        con.executemany(
            "INSERT INTO proposition VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(r["id"], r["issue_id"], r["text_en"], r["text_fr"], r.get("lane"), r.get("parent"),
              json.dumps(r.get("rivals", [])), r.get("article_ref"), r.get("first_meeting"), r.get("last_meeting"),
              r.get("status", "draft"), json.dumps(r.get("origins", [])), json.dumps(r.get("members", [])),
              json.dumps(r.get("addressed_in", [])), json.dumps(r.get("sources", []), ensure_ascii=False),
              f.name) for r in rows])
        con.commit()
    return {"propositions": len(rows), "file": f.name}


def meeting_slice(n: int, rows: list[dict] | None = None, cap: int = 220) -> list[dict]:
    """Propositions a meeting is coded against: raised or addressed in it, or live in its period on an issue the
    meeting discusses (first ≤ n ≤ last), plus their parents/rivals. Ordered by issue then id; capped."""
    rows = rows if rows is not None else load_registry()
    by_id = {r["id"]: r for r in rows}
    tag = f"m{n:02d}."
    direct = {r["id"] for r in rows if any(m.startswith(tag) for m in r.get("members", []))}
    issues = {by_id[i]["issue_id"] for i in direct}
    live = {r["id"] for r in rows if r["issue_id"] in issues
            and (r.get("first_meeting") or 99) <= n <= (r.get("last_meeting") or 0)}
    keep = direct | live
    for i in list(keep):
        r = by_id[i]
        keep |= {x for x in [r.get("parent"), *r.get("rivals", [])] if x in by_id}
    out = sorted((by_id[i] for i in keep), key=lambda r: (r["issue_id"], r["id"]))
    if len(out) > cap:  # keep direct ones first
        out = sorted(out, key=lambda r: (r["id"] not in direct, r["issue_id"], r["id"]))[:cap]
    return [{"id": r["id"], "issue_id": r["issue_id"], "text_en": r["text_en"], "text_fr": r["text_fr"],
             "parent": r.get("parent"), "rivals": r.get("rivals", []), "article_ref": r.get("article_ref")}
            for r in out]
