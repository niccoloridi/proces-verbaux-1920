"""Stable, bilingual model inputs built from the foundation snapshot and roster."""

import json
from collections.abc import Iterable
from pathlib import Path

import yaml

from pv1920.db.load import connect

from . import config


def read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")


def load_roster() -> dict:
    return yaml.safe_load(config.ROSTER_FILE.read_text(encoding="utf-8"))


def load_segments() -> list[dict]:
    return sorted(read_jsonl(config.SEGMENTS_FILE), key=lambda row: row["ord"])


def packet_segments(segments: list[dict]) -> list[dict]:
    turns = read_jsonl(config.TURNS_FILE) if config.TURNS_FILE.exists() else []
    by_id = {s["id"]: s for s in load_segments()} if turns else {}
    turn_map = {}
    for turn in turns:
        ids = turn.get("seg_ids", turn.get("segment_ids", []))
        if not ids and turn.get("seg_from") in by_id and turn.get("seg_to") in by_id:
            start, end = by_id[turn["seg_from"]]["ord"], by_id[turn["seg_to"]]["ord"]
            ids = [sid for sid, segment in by_id.items() if start <= segment["ord"] <= end]
        for sid in ids:
            if sid in turn_map:
                raise ValueError(f"Multiple turns cover segment {sid}")
            turn_map[sid] = turn
    result = []
    for segment in segments:
        row = {key: segment.get(key) for key in ("id", "meeting", "doc", "fr_text", "en_text")}
        # Full-width source rows must remain available to an annotator too.
        if segment.get("full_text"):
            row["full_text"] = segment["full_text"]
        if turn := turn_map.get(segment["id"]):
            row.update(turn_id=turn["id"], speaker_id=turn.get("speaker_id"), capacity=turn.get("capacity"))
        result.append(row)
    return result


def meeting_packet(n: int, *, write: bool = True) -> dict:
    db = connect()
    try:
        record = db.execute("SELECT * FROM meeting WHERE n=?", (n,)).fetchone()
    finally:
        db.close()
    if record is None:
        raise ValueError(f"Unknown meeting: {n}")
    roster = load_roster()
    presence = next((m for m in roster["meetings"] if m["n"] == n), None)
    if presence is None:
        raise ValueError(f"Meeting {n} has no curated presence list")
    meeting = dict(record) | presence
    packet = {
        "meeting": meeting,
        "present": presence["present"],
        "persons": roster["persons"],
        "segments": packet_segments([s for s in load_segments() if s["meeting"] == n]),
    }
    if write:
        write_json(config.BUILD_DIR / "packets" / f"m{n:02d}.json", packet)
    return packet


def segment_batches(ids: Iterable[str], max_chars: int = 12000) -> list[list[dict]]:
    """Pack complete segments, measuring their JSON representation, in requested order.

    An individual oversized segment is kept whole in its own batch so quotes and IDs
    retain their meaning. No segment is silently truncated or omitted.
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    source = {s["id"]: s for s in load_segments()}
    ids = list(ids)
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate segment IDs")
    missing = set(ids) - source.keys()
    if missing:
        raise ValueError(f"Unknown segment IDs: {sorted(missing)}")
    batches, batch, size = [], [], 2
    for segment in packet_segments([source[sid] for sid in ids]):
        length = len(json.dumps(segment, ensure_ascii=False)) + (2 if batch else 0)
        if batch and size + length > max_chars:
            batches.append(batch)
            batch, size = [], 2
            length = len(json.dumps(segment, ensure_ascii=False))
        batch.append(segment)
        size += length
    if batch:
        batches.append(batch)
    return batches
