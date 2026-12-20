"""Mount router on the host app; optionally set app.state.db to a built database."""

import json
import sqlite3
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from pv1920 import paths

router = APIRouter(prefix="/api/speakers", tags=["speakers"])


def database(request: Request):
    db = Path(getattr(request.app.state, "db", paths.DB))
    try:
        connection = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("SELECT id FROM person LIMIT 1")
        connection.execute("SELECT id FROM turn LIMIT 1")
    except sqlite3.Error as exc:
        if "connection" in locals():
            connection.close()
        raise HTTPException(503, "Speakers unavailable; run the speakers stage after pv build") from exc
    try:
        yield connection
    finally:
        connection.close()


def _persons(connection) -> list[dict]:
    rows = connection.execute("""
        SELECT p.*, COALESCE(t.turns,0) AS turns, COALESCE(t.cued_turns,0) AS cued_turns,
               COALESCE(t.words_fr,0) AS words_fr, COALESCE(t.words_en,0) AS words_en,
               COALESCE(a.meetings_present,0) AS meetings_present
        FROM person p
        LEFT JOIN (SELECT speaker_id, COUNT(*) AS turns, SUM(conf='cued') AS cued_turns,
                          SUM(words_fr) AS words_fr, SUM(words_en) AS words_en
                   FROM turn WHERE conf!='unresolved' GROUP BY speaker_id) t ON t.speaker_id=p.id
        LEFT JOIN (SELECT person_id, COUNT(*) AS meetings_present
                   FROM presence GROUP BY person_id) a ON a.person_id=p.id
        ORDER BY CASE p.role WHEN 'member' THEN 0 WHEN 'adviser' THEN 1
                            WHEN 'secretariat' THEN 2 WHEN 'guest' THEN 3 ELSE 4 END, p.name
    """)
    persons = []
    for row in rows:
        person = dict(row)
        for field in ("forms_fr", "forms_en", "cue_keys"):
            person[field] = json.loads(person[field])
        persons.append(person)
    return persons


def _turns(connection, where: str, value) -> list[dict]:
    # where is an internal SQL constant, never a request-supplied expression.
    turns = []
    for row in connection.execute(f"SELECT * FROM turn WHERE {where} ORDER BY meeting,n", (value,)):
        turn = dict(row)
        for field in ("cue_fr", "cue_en", "flags"):
            turn[field] = json.loads(turn[field])
        segments = list(connection.execute("""
            SELECT s.id,s.fr_text,s.en_text FROM turn_segment ts JOIN segment s ON s.id=ts.seg_id
            WHERE ts.turn_id=? ORDER BY ts.ord
        """, (turn["id"],)))
        turn["seg_ids"] = [s["id"] for s in segments]
        for lang in ("fr", "en"):
            turn[f"snippet_{lang}"] = " ".join(s[f"{lang}_text"] or "" for s in segments).strip()[:200]
        turns.append(turn)
    return turns


Database = Annotated[sqlite3.Connection, Depends(database)]


@router.get("/persons")
def persons(connection: Database):
    return _persons(connection)


@router.get("/persons/{person_id}")
def person(person_id: str, connection: Database):
    profile = next((p for p in _persons(connection) if p["id"] == person_id), None)
    if profile is None:
        raise HTTPException(404, "Person not found")
    turns = _turns(connection, "speaker_id=?", person_id)
    present = {r["meeting"]: dict(r) for r in connection.execute(
        "SELECT * FROM presence WHERE person_id=?", (person_id,))}
    totals = {r["meeting"]: dict(r) for r in connection.execute("""
        SELECT meeting,COUNT(*) AS turns,SUM(words_fr) AS words_fr,SUM(words_en) AS words_en
        FROM turn WHERE speaker_id=? AND conf!='unresolved' GROUP BY meeting
    """, (person_id,))}
    dates = dict(connection.execute("SELECT n,date FROM meeting"))
    strip = []
    for n in range(1, 36):
        entry = present.get(n, {})
        strip.append({"meeting": n, "date": dates.get(n), "kind": entry.get("kind", "absent"),
                      "note": entry.get("note"), **totals.get(n, {"turns": 0, "words_fr": 0, "words_en": 0})})
    return {**profile, "presence": strip, "turns_per_meeting": [e["turns"] for e in strip],
            "words_per_meeting": [{"meeting": e["meeting"], "fr": e["words_fr"], "en": e["words_en"]}
                                  for e in strip], "turn_list": turns,
            "excluded_unresolved_turns": connection.execute(
                "SELECT COUNT(*) FROM turn WHERE conf='unresolved'").fetchone()[0]}


@router.get("/meetings/{number}/turns")
def meeting_turns(number: int, connection: Database):
    if connection.execute("SELECT 1 FROM meeting WHERE n=?", (number,)).fetchone() is None:
        raise HTTPException(404, "Meeting not found")
    return _turns(connection, "meeting=?", number)
