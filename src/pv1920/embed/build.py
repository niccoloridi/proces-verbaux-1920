"""Build separate language/window vectors for every nonempty segment."""

import hashlib
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from pv1920 import paths
from pv1920.embed.engine import BUILD, Engine, get_engine, model_slug

SEGMENTS = paths.ROOT / "data/build/segments/segments.jsonl"


def fingerprint(path: Path) -> dict:
    return {
        "path": str(path.relative_to(paths.ROOT)),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def language(text: str) -> str:
    """Stopword ratio for unpaired full-width rows; ties default to French."""
    import re

    words = re.findall(r"[^\W\d_]+", text.lower())
    fr = set(
        [
            "le",
            "la",
            "les",
            "de",
            "du",
            "des",
            "un",
            "une",
            "et",
            "est",
            "sont",
            "dans",
            "pour",
            "avec",
            "au",
            "aux",
            "que",
            "qui",
            "sur",
            "en",
            "ce",
            "cette",
            "il",
        ]
    )
    en = set(
        [
            "the",
            "a",
            "an",
            "of",
            "and",
            "is",
            "are",
            "in",
            "for",
            "with",
            "to",
            "that",
            "which",
            "on",
            "this",
            "it",
            "shall",
            "by",
            "from",
            "be",
        ]
    )
    denominator = max(1, len(words))
    return (
        "en"
        if sum(w in en for w in words) / denominator > sum(w in fr for w in words) / denominator
        else "fr"
    )


def segment_texts(row: dict):
    for lang in ("fr", "en"):
        if text := (row.get(f"{lang}_text") or "").strip():
            yield lang, text
    if text := (row.get("full_text") or "").strip():
        yield language(text), text


def windows(text: str) -> list[str]:
    words = text.split()
    if len(words) <= 350:
        return [text]
    result = []
    for start in range(0, len(words), 250):
        result.append(" ".join(words[start : start + 300]))
        if start + 300 >= len(words):
            break
    return result


def run(engine: Engine | None = None) -> dict:
    start = time.perf_counter()
    engine = engine or get_engine()
    rows = [json.loads(line) for line in SEGMENTS.read_text().splitlines() if line.strip()]
    index, texts = [], []
    for row in rows:
        for lang, text in segment_texts(row):
            for window, chunk in enumerate(windows(text)):
                index.append({"seg_id": row["id"], "lang": lang, "window": window})
                texts.append(chunk)
    vectors = engine.embed(texts, "doc")
    destination = BUILD / model_slug(engine.model_id)
    destination.mkdir(parents=True, exist_ok=True)
    # Publish the manifest last; a partially written matrix is never a valid completed build.
    temporary = destination / "vectors.tmp.npy"
    np.save(temporary, vectors.astype(np.float16))
    temporary.replace(destination / "vectors.f16.npy")
    (destination / "index.json").write_text(json.dumps(index, ensure_ascii=False))
    summary = {
        "model": engine.model_id,
        "local_path": getattr(engine, "local_path", None),
        "device": getattr(engine, "device", None) or "cache (no inference)",
        "segments": len(rows),
        "embedded_segments": len({r["seg_id"] for r in index}),
        "vectors": len(index),
        "dimensions": vectors.shape[1],
        "languages": {lang: sum(r["lang"] == lang for r in index) for lang in ("fr", "en")},
        "inputs": [fingerprint(SEGMENTS)],
        "seconds": time.perf_counter() - start,
        "built_utc": datetime.now(UTC).isoformat(),
    }
    marker = BUILD / "MODEL_READY"
    if marker.exists():
        summary["inputs"].append(fingerprint(marker))
    (destination / "manifest.json").write_text(json.dumps(summary, indent=2))
    (BUILD / "prov.json").write_text(json.dumps(summary, indent=2))
    # Register only the embedding tables; do not touch the shared schema.
    import sqlite3

    with sqlite3.connect(paths.DB) as db:
        db.executescript(Path(__file__).with_name("schema.sql").read_text())
        db.execute("DELETE FROM embed_model WHERE model=?", (engine.model_id,))
        db.execute(
            "INSERT INTO embed_model VALUES (?,?,?,?,?)",
            (engine.model_id, str(destination), len(index), vectors.shape[1], summary["built_utc"]),
        )
    return summary
