"""Build speaker products after the segment build, then replace only the speaker tables.

Integration: call run() after the segments/database build, include the speakers
router, and register members.render plus members.css in the SPA's /who route.
Unresolved turns have a null speaker; statistics never attribute them to a person.
"""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

from pv1920 import paths

from .roster import ROSTER_PATH, load_roster
from .turns import build_turns

OUTPUT = paths.ROOT / "data/build/speakers"
SEGMENTS = paths.ROOT / "data/build/segments/segments.jsonl"
SCHEMA = Path(__file__).with_name("schema.sql")


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _load_tables(db: Path, roster: dict, turns: list[dict]) -> None:
    # mode=rw deliberately refuses to create an empty database before the segment build exists.
    with sqlite3.connect(f"{db.resolve().as_uri()}?mode=rw", uri=True) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript(SCHEMA.read_text(encoding="utf-8"))
        connection.execute("BEGIN IMMEDIATE")
        # Later stages (documents) reference turns and persons. Check references at COMMIT, not per DELETE:
        # the reload restores the same deterministic ids, and a genuinely inconsistent reload still fails.
        connection.execute("PRAGMA defer_foreign_keys=ON")
        for table in ("turn_segment", "turn", "presence", "person"):
            connection.execute(f"DELETE FROM {table}")
        for person in roster["persons"]:
            present = [m["n"] for m in roster["meetings"]
                       if person["id"] in m.get("present", []) + m.get("others", [])]
            connection.execute(
                "INSERT INTO person VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (person["id"], person["name"], _json(person["forms_fr"]), _json(person["forms_en"]),
                 person.get("state"), person.get("seat"), person["role"], person["orig_lang"],
                 _json(person["cue_keys"]), person.get("note"), min(present) if present else None,
                 max(present) if present else None),
            )
        for meeting in roster["meetings"]:
            for key, kind in (("present", "present"), ("others", "other")):
                for pid in meeting.get(key, []):
                    partial = meeting.get("partial", {}).get(pid)
                    connection.execute("INSERT INTO presence VALUES (?,?,?,?)",
                                       (meeting["n"], pid, "partial" if partial else kind, partial))
        for turn in turns:
            connection.execute("INSERT INTO turn VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                               tuple(_json(turn[k]) if k in {"cue_fr", "cue_en", "flags"} else turn[k]
                                     for k in ("id", "meeting", "n", "speaker_id", "capacity", "conf",
                                               "orig_lang", "cue_fr", "cue_en", "flags",
                                               "words_fr", "words_en")))
            connection.executemany("INSERT INTO turn_segment VALUES (?,?,?)",
                                   [(turn["id"], sid, n) for n, sid in enumerate(turn["seg_ids"], 1)])


def run() -> dict:
    started = perf_counter()
    roster = load_roster()
    segments = [json.loads(line) for line in SEGMENTS.read_text(encoding="utf-8").splitlines() if line]
    turns, repair, stats = build_turns(segments, roster)
    _load_tables(paths.DB, roster, turns)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for name, rows in (("turns.jsonl", turns), ("repair_queue.jsonl", repair)):
        (OUTPUT / name).write_text("".join(_json(row) + "\n" for row in rows), encoding="utf-8")
    summary = {"stage": "speakers", "persons": len(roster["persons"]), "turns": len(turns),
               "turn_segments": sum(len(t["seg_ids"]) for t in turns), **stats}
    report = {"summary": summary,
              "top_10_disagreements": [r for r in repair if "fr_en_disagree" in r["reasons"]][:10],
              "deviations": [],
              "open_problems": ["Unresolved openings and bilingual disagreements require adjudication; "
                                "the deterministic stage does not apply speculative repairs.",
                                "No gold annotations were supplied, so gold precision/recall and "
                                "turn-boundary F1 have not been measured."],
              "integration": {"status": "Wired into the application and the pv build pipeline.",
                              "stage": "pv1920.speakers.stage.run() after the database load",
                              "router": "pv1920.server.routes_speakers.router; optional app.state.db",
                              "view": "members.render(root, state, api) for /who and /who/:id",
                              "adapter": "members.speakersApi or api.speakers with persons()/person(id)",
                              "stylesheet": "/static/css/members.css",
                              "chip": "members.speakerChip(turn)"}}
    (OUTPUT / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    inputs = [SEGMENTS, ROSTER_PATH, *sorted(Path(__file__).parent.glob("*.py")), SCHEMA]
    provenance = {"stage": "speakers", "built_utc": datetime.now(UTC).isoformat(),
                  "elapsed_seconds": round(perf_counter() - started, 6),
                  "inputs": [{"path": str(p.relative_to(paths.ROOT)),
                              "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in inputs],
                  "counts": summary,
                  "rules": {"conflict_precedence": "fr", "missing_witness_is_disagreement": True,
                            "disagreement_denominator": "minutes segments with at least one cue",
                            "unresolved_speaker": None,
                            "closing": "exclude closing formula and following matter until next meeting",
                            "collective": "cue-less decision segment; explicit speaker cue takes precedence"}}
    (OUTPUT / "prov.json").write_text(_json(provenance) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    print(_json(run()))
