"""Idempotent, offline stage: revalidate saved annotations and load only our table."""

import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from pv1920 import paths

from . import config, packets
from .cache import dumps, sha, timestamp
from .engines import MODELS
from .tasks import REGISTRY
from .validate import validate_row

SCHEMA = Path(__file__).with_name("schema.sql")
PROV_FIELDS = {"engine", "model", "prompt_id", "prompt_sha", "schema_sha", "pass", "run_id", "ts"}


def run() -> dict:
    """Materialize existing exports; annotation API calls require annotate.run explicitly."""
    started = time.monotonic()
    if not paths.DB.exists():
        raise FileNotFoundError("Run pv build before the annotation stage")
    segments = {s["id"]: s for s in packets.load_segments()}
    allowed_ids = set(segments)
    roster = packets.load_roster()
    inputs = [config.SEGMENTS_FILE, config.ROSTER_FILE, SCHEMA]
    if config.TURNS_FILE.exists():
        inputs.append(config.TURNS_FILE)
    valid, rejected, records, files = [], [], [], 0
    for source in sorted(config.OUTPUT_DIR.glob("*/*.p*.jsonl")):
        match = re.fullmatch(r"(.+)\.p([1-9]\d*)\.jsonl", source.name)
        if not match:
            continue
        files += 1
        inputs.append(source)
        scope, p = match[1], int(match[2])
        for row in packets.read_jsonl(source):
            try:
                if not isinstance(row, dict) or not isinstance(row.get("prov"), dict):
                    raise ValueError("Missing provenance object")
                prov = row.get("prov", {})
                if not prov.keys() >= PROV_FIELDS or type(prov["pass"]) is not int or prov["pass"] != p:
                    raise ValueError("Missing or inconsistent provenance")
                if prov["engine"] not in MODELS or prov["model"] != MODELS[prov["engine"]]:
                    raise ValueError("Unknown provenance engine/model")
                task = REGISTRY.get(source.parent.name)
                checked = validate_row(
                    row,
                    segments,
                    roster,
                    allowed_ids=allowed_ids,
                    references=task.references if task else None,
                )
            except ValueError as exc:
                rejected.append({"file": str(source), "row": row, "reason": str(exc)})
                continue
            evidence = checked["evidence"]
            valid.append(checked)
            records.append(
                (
                    source.parent.name,
                    scope,
                    p,
                    evidence["seg_id"],
                    evidence["lang"],
                    evidence["start"],
                    evidence["end"],
                    evidence["quote"],
                    dumps(checked),
                )
            )
    with closing(sqlite3.connect(paths.DB)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA.read_text(encoding="utf-8"))
        db.execute("DELETE FROM annotation_row")
        db.executemany(
            "INSERT INTO annotation_row "
            "(task, scope, pass_number, seg_id, lang, start, end, quote, row_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            records,
        )
    packets.write_jsonl(config.BUILD_DIR / "annotations.jsonl", valid)
    packets.write_jsonl(config.BUILD_DIR / "stage/rejected.jsonl", rejected)
    summary = {
        "rows": len(valid),
        "rejected": len(rejected),
        "files": files,
        "ts": timestamp(),
        "wall_time_s": time.monotonic() - started,
        "inputs": [{"path": str(path), "sha256": sha(path.read_bytes())} for path in inputs],
    }
    packets.write_json(config.BUILD_DIR / "prov.json", summary)
    return summary
