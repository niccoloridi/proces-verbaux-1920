"""Evidence normalization with a character map back to the unmodified witness."""

import re
import sqlite3
from collections.abc import Mapping
from pathlib import Path

from pv1920.db.load import connect

QUOTES = dict.fromkeys("„“”«»\"'’‘‚", '"')
DASHES = dict.fromkeys("‐‑‒–—−", "-")


def _normalize(text: str) -> tuple[str, list[tuple[int, int]]]:
    chars = []
    # Remove OCR/line-break hyphenation only between letters; preserve normal hyphens.
    removed = set()
    for match in re.finditer(r"(?<=[^\W\d_])[-‐‑‒–—−\u00ad]\s+(?=[^\W\d_])", text):
        removed.update(range(match.start(), match.end()))
    for i, char in enumerate(text):
        if i in removed or char == "\u00ad":
            continue
        char = QUOTES.get(char, DASHES.get(char, char))
        if char.isspace():
            if chars and chars[-1][0] == " ":
                chars[-1] = (" ", chars[-1][1], i + 1)
            else:
                chars.append((" ", i, i + 1))
        else:
            chars.append((char, i, i + 1))
    while chars and chars[0][0] == " ":
        chars.pop(0)
    while chars and chars[-1][0] == " ":
        chars.pop()
    return "".join(c[0] for c in chars), [(c[1], c[2]) for c in chars]


def quote_ok(seg_text: str, quote: str) -> tuple[int, int] | None:
    """Return [start, end) Python character offsets, or None for invalid evidence."""
    text, offsets = _normalize(seg_text)
    needle, _ = _normalize(quote)
    if not needle or len(needle.split()) > 40:
        return None
    start = text.find(needle)
    if start < 0:
        return None
    return offsets[start][0], offsets[start + len(needle) - 1][1]


def speaker_ok(meeting: int | dict, person_id: str, roster: dict) -> bool:
    n = meeting["n"] if isinstance(meeting, dict) else meeting
    record = next((m for m in roster["meetings"] if m["n"] == n), None)
    if record is None:
        return False
    allowed = {
        *record.get("present", []),
        *record.get("others", []),
        "collective",
        record.get("chair"),
        record.get("president_id"),
    }
    return person_id is not None and person_id in allowed


def ids_exist(
    references: Mapping[str, str | int | list], db: Path | sqlite3.Connection | None = None
) -> bool:
    """Check table -> IDs (or table.column -> IDs) with bound values and safe identifiers.

    Meeting uses n; other tables default to id. Missing tables fail closed.
    """
    owned = not isinstance(db, sqlite3.Connection)
    connection = connect(db) if owned else db
    try:
        for target, values in references.items():
            table, _, column = target.partition(".")
            column = column or ("n" if table == "meeting" else "id")
            if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in (table, column)):
                raise ValueError(f"Unsafe reference target: {target}")
            columns = {row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')}
            if column not in columns:
                return False
            for value in values if isinstance(values, list | tuple | set) else [values]:
                if not isinstance(value, str | int) or isinstance(value, bool):
                    return False
                try:
                    row = connection.execute(
                        f'SELECT 1 FROM "{table}" WHERE "{column}"=?', (value,)
                    ).fetchone()
                except sqlite3.OperationalError:
                    return False
                if row is None:
                    return False
        return True
    finally:
        if owned:
            connection.close()


REFERENCES = {
    "seg_id": "segment",
    "seg_ids": "segment",
    "turn_id": "turn",
    "context_turn_id": "turn",
    "origin_turn": "turn",
    "prop_id": "proposition",
    "term_id": "index_term",
    "annex_id": "annex",
    "note_id": "note",
    "lineage_id": "lineage",
    "version_id": "provision_version",
    "meeting": "meeting",
}


def validate_row(
    row: dict,
    segments: Mapping[str, dict],
    roster: dict,
    *,
    allowed_ids: set[str],
    references: Mapping[str, str] | None = None,
) -> dict:
    """Validate a task-independent row and replace supplied offsets with verified ones."""
    if not isinstance(row, dict):
        raise ValueError("Expected an output row object")
    row = dict(row)
    # A task may disable a default reference by mapping it to "" (e.g. step-1 proposals mint new prop_ids).
    ref_fields = {k: v for k, v in (REFERENCES | dict(references or {})).items() if v}
    persons = {person["id"]: person for person in roster["persons"]}
    referenced_people = set()

    def check_refs(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"person_id", "speaker_id"} and item is not None:
                    if not isinstance(item, str) or item not in persons:
                        raise ValueError(f"Unknown {key}: {item}")
                    referenced_people.add(item)
                if key in ref_fields and item is not None and not ids_exist({ref_fields[key]: item}):
                    raise ValueError(f"Unknown {key}: {item}")
                check_refs(item)
        elif isinstance(value, list):
            for item in value:
                check_refs(item)

    check_refs(row)
    evidence = row.get("evidence")
    if evidence is None:
        evidence = {k: row[k] for k in ("seg_id", "quote", "lang") if k in row}
        if "quote_lang" in row:
            evidence["lang"] = row["quote_lang"]
    if not isinstance(evidence, dict):
        raise ValueError("Expected one evidence object per output row")
    sid, quote = evidence.get("seg_id"), evidence.get("quote")
    if not isinstance(sid, str) or sid not in allowed_ids or sid not in segments:
        raise ValueError(f"Evidence segment outside request: {sid}")
    if row.get("seg_id", sid) != sid:
        raise ValueError("Row seg_id differs from evidence seg_id")
    if not isinstance(quote, str):
        raise ValueError("Missing evidence quote")
    segment = segments[sid]
    if "meeting" in row and row["meeting"] != segment["meeting"]:
        raise ValueError("Row meeting differs from evidence meeting")
    for person in referenced_people:
        if not speaker_ok(segment["meeting"], person, roster):
            raise ValueError(f"Speaker not present: {person}")
    person_id = row.get("person_id", row.get("speaker_id"))
    if row.get("person_id") and row.get("speaker_id") and row["person_id"] != row["speaker_id"]:
        raise ValueError("person_id differs from speaker_id")
    if person_id is not None:
        if person_id not in persons or not speaker_ok(segment["meeting"], person_id, roster):
            raise ValueError(f"Speaker not present: {person_id}")
        required_lang = persons[person_id]["orig_lang"]
    else:
        required_lang = None
    lang = evidence.get("lang")
    if lang is not None and lang not in {"fr", "en", "full"}:
        raise ValueError(f"Unknown evidence language: {lang}")
    if required_lang and lang and required_lang != lang:
        raise ValueError("Evidence language differs from speaker's original language")
    candidates = [lang or required_lang] if lang or required_lang else ["fr", "en", "full"]
    # One-sided and unpaired segments keep their text in full_text, with fr_text/en_text empty.
    # A quote labelled fr/en is then checked against full_text (audit of rejected tags, 2026-11-24).
    if candidates[0] in {"fr", "en"} and not (segment.get(f"{candidates[0]}_text") or "").strip():
        candidates.append("full")
    for candidate in candidates:
        offsets = quote_ok(segment.get(f"{candidate}_text", "") or "", quote)
        if offsets is not None:
            row["evidence"] = {
                "seg_id": sid,
                "lang": candidate,
                "start": offsets[0],
                "end": offsets[1],
                "quote": quote,
            }
            row["source"] = "llm"
            return row
    raise ValueError("Quote is not verbatim evidence (or exceeds 40 words)")
