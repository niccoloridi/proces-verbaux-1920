"""Idempotent provisions build. Run with python -m pv1920.provisions.stage after pv build."""

import hashlib
import json
import sqlite3
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import yaml

from pv1920 import paths

from .cues import harvest, meeting31_ledger
from .units import extract_d01, extract_pv

OUTPUT = paths.ROOT / "data" / "build" / "provisions"
REGISTRY = paths.ROOT / "data" / "curated" / "texts.yaml"
D01 = paths.ROOT / "data" / "derived" / "mistral" / "d01"
SCHEMA = Path(__file__).with_name("schema.sql")


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def write_jsonl(path, records):
    path.write_text("".join(dumps(record) + "\n" for record in records), encoding="utf-8")


def run() -> dict:
    started = time.perf_counter()
    segment_path = paths.ROOT / "data" / "build" / "segments" / "segments.jsonl"
    if not paths.DB.is_file() or not segment_path.is_file():
        raise FileNotFoundError("Segment database and segments required; run pv build first")
    registry = yaml.safe_load(REGISTRY.read_text(encoding="utf-8"))
    texts = registry["texts"]
    segments = [json.loads(line) for line in segment_path.read_text(encoding="utf-8").splitlines()]
    inputs = [REGISTRY, segment_path]
    versions, warnings = extract_pv(texts, segments)
    for text in texts:
        if text["src"] != "d01":
            continue
        files = [D01 / f"p{pdf:04d}.json" for pdf in range(text["pdf"][0], text["pdf"][1] + 1)]
        pages = [json.loads(file.read_text(encoding="utf-8")) for file in files]
        units, issues = extract_d01(text, pages)
        versions.extend(units)
        warnings.extend(issues)
        inputs.extend(files)
    cues = harvest(segments)
    segment_map = {s["id"]: s for s in segments}
    for cue in cues:
        source = segment_map[cue["evidence"]["seg_id"]]
        cue["meeting"] = source["meeting"]
        cue["pdf_from"], cue["pdf_to"] = source["pdf_from"], source["pdf_to"]
    ledger = meeting31_ledger(segments)
    counts = {text["id"]: sum(v["text_id"] == text["id"] for v in versions) for text in texts}
    missing = Counter(v["text_id"] for v in versions if "en_missing" in v["flags"])
    for text in texts:
        text["n_versions"] = counts[text["id"]]
        text["n_en_missing"] = missing[text["id"]]
        text["stage_label"] = registry["stages"][text["stage"]]
    if len({v["id"] for v in versions}) != len(versions):
        raise ValueError("Duplicate provision identifiers")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(paths.DB, timeout=60) as connection:
        # Refuse to create a standalone DB accidentally; the segment build must already be loaded.
        connection.execute("SELECT id FROM segment LIMIT 1")
        connection.executescript(SCHEMA.read_text(encoding="utf-8"))
        # Later stages reference these rows: check foreign keys at COMMIT (the same ids are reloaded).
        connection.execute("BEGIN")
        connection.execute("PRAGMA defer_foreign_keys=ON")
        for table in ("provision_para", "provision_version", "provision_text", "provision_cue"):
            connection.execute(f"DELETE FROM {table}")
        connection.executemany("INSERT INTO provision_text VALUES (?,?,?,?)",
                               [(t["id"], t["stage"], i, dumps(t)) for i, t in enumerate(texts)])
        connection.executemany("INSERT INTO provision_version VALUES (?,?,?,?,?,?,?,?,?,?)", [
            (v["id"], v["text_id"], v["stage"], v["chapter"], v["num"], v["num_sort"], i,
             v["fr"], v["en"], dumps(v)) for i, v in enumerate(versions)])
        connection.executemany("INSERT INTO provision_para VALUES (?,?,?,?,?,?,?)", [
            (p["id"], v["id"], p["n"], p["fr"], p["en"], p["seg_id"], dumps(p))
            for v in versions for p in v["paras"]])
        connection.executemany("INSERT INTO provision_cue VALUES (?,?,?,?,?,?,?,?)", [
            (c["id"], c["kind"], c["evidence"]["seg_id"], c["evidence"]["lang"], c["evidence"]["start"],
             c["evidence"]["end"], c["evidence"]["quote"], dumps(c)) for c in cues])
    for name, records in (("texts", texts), ("versions", versions), ("cues", cues),
                          ("m31_ledger", ledger), ("warnings", warnings)):
        write_jsonl(OUTPUT / f"{name}.jsonl", records)
    summary = {"texts": len(texts), "versions": len(versions),
               "paragraphs": sum(len(v["paras"]) for v in versions),
               "cues": len(cues), "m31_ledger": len(ledger), "per_text": counts,
               "en_missing": dict(missing), "warnings": len(warnings)}
    provenance = {"stage": "provisions", "build_utc": datetime.now(UTC).isoformat(),
                  "inputs": [{"path": str(p.relative_to(paths.ROOT)),
                              "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in inputs],
                  "counts": summary, "elapsed_seconds": round(time.perf_counter() - started, 3)}
    (OUTPUT / "prov.json").write_text(dumps(provenance) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    print(dumps(run()))
