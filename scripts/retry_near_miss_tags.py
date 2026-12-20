"""Retry near-miss and unanchored concept tags with the model (audit of rejected tags, 2026-11-24).

Run after scripts/revalidate_concept_tags.py. For every rejected tag that was accepted only as a
near-miss (anchored to the source span) or discarded without an acceptable anchor, the model is shown
the one segment and the one concept and asked either for an EXACT quotation from that segment, or to
say the concept does not apply.

Outcomes, per (segment, concept):
  retried_exact  the new quotation passes the validator -> concept_tags/retried.p1.jsonl
  withdrawn      the model says the concept does not apply -> a near-miss tag is removed from
                 concept_tags/revalidated.p1.jsonl
  unresolved     the concept applies but the quotation still fails -> a near-miss keeps its
                 source-span anchor; a discarded tag stays discarded
The full audit (packet, response, outcome, provenance) goes to
data/build/annotate/concept_tags_luna/retried.jsonl.

  uv run python scripts/retry_near_miss_tags.py [--dry-run]
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import datetime as dt
import hashlib
import json
import sqlite3
from pathlib import Path

import yaml

from pv1920 import paths
from pv1920.annotate.engines import MODELS, EngineError, LunaClient
from pv1920.annotate.validate import validate_row

ROOT = paths.ROOT
LOG = ROOT / "data/build/annotate/concept_tags_luna"
REJECTED, REVALIDATED, AUDIT = LOG / "rejected.jsonl", LOG / "revalidated.jsonl", LOG / "retried.jsonl"
SLIM = ROOT / "data/derived/annotations/concept_tags"
SLIM_REVALIDATED, SLIM_RETRIED = SLIM / "revalidated.p1.jsonl", SLIM / "retried.p1.jsonl"

PROMPT = (ROOT / "src/pv1920/annotate/prompts/concept_tag_retry.md").read_text(encoding="utf-8")

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["applies", "quote", "field"],
    "properties": {
        "applies": {"type": "boolean"},
        "quote": {"type": "string"},
        "field": {"type": "string", "enum": ["fr", "en", "full"]},
    },
}


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def targets(db: sqlite3.Connection) -> list[dict]:
    """Near-miss tags accepted by re-validation, and tags it discarded for want of an anchor."""
    concepts = {r[0] for r in db.execute("select id from concept")}
    revalidated = load(REVALIDATED)
    kept = {
        (x["revalidation"]["model_seg_id"], x["revalidation"]["model_quote"], x["concept"])
        for x in revalidated
    }
    out, seen = [], set()
    for x in revalidated:
        if x["revalidation"]["class"] == "near":
            key = (x["seg_id"], x["concept"])
            if key not in seen:
                seen.add(key)
                out.append(
                    {
                        "seg_id": x["seg_id"],
                        "concept": x["concept"],
                        "salience": x["salience"],
                        "previous": "near",
                        "model_quote": x["revalidation"]["model_quote"],
                    }
                )
    for r in load(REJECTED):
        row = r["row"]
        key = (row["seg_id"], row["concept"])
        if (
            row["concept"] in concepts
            and (row["seg_id"], row["quote"], row["concept"]) not in kept
            and key not in seen
        ):
            seen.add(key)
            out.append(
                {
                    "seg_id": row["seg_id"],
                    "concept": row["concept"],
                    "salience": row["salience"],
                    "previous": "discarded",
                    "model_quote": row["quote"],
                }
            )
    return out


def packet(t: dict, seg: dict, concept: dict) -> dict:
    data = json.loads(concept["data"] or "{}")
    return {
        "segment": {
            "id": t["seg_id"],
            "fr": seg["fr_text"] or "",
            "en": seg["en_text"] or "",
            "full": seg["full_text"] or "",
        },
        "concept": {
            "id": concept["id"],
            "pref_fr": concept["pref_fr"],
            "pref_en": concept["pref_en"],
            "alt_fr": json.loads(concept["alt_fr"] or "[]"),
            "alt_en": json.loads(concept["alt_en"] or "[]"),
            "scope_note": concept["scope_note_en"] or data.get("scope_note_en") or "",
        },
    }


async def run(dry_run: bool) -> None:
    db = sqlite3.connect(paths.DB)
    db.row_factory = sqlite3.Row
    segs = {
        r["id"]: dict(r) for r in db.execute("select id, meeting, fr_text, en_text, full_text from segment")
    }
    concepts = {r["id"]: dict(r) for r in db.execute("select * from concept")}
    roster = yaml.safe_load((ROOT / "data/curated/roster.yaml").read_text())
    todo = targets(db)
    print(f"retry targets: {len(todo)}", dict(collections.Counter(t["previous"] for t in todo)))
    if dry_run:
        print(
            json.dumps(
                packet(todo[0], segs[todo[0]["seg_id"]], concepts[todo[0]["concept"]]), ensure_ascii=False
            )[:800]
        )
        return
    prompt_sha = hashlib.sha256((PROMPT + json.dumps(SCHEMA, sort_keys=True)).encode()).hexdigest()
    run_id = "retry-" + dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")

    async with LunaClient(concurrency=30) as client:

        async def one(t):
            pk = packet(t, segs[t["seg_id"]], concepts[t["concept"]])
            try:
                result = await client.generate(
                    prompt=PROMPT, schema=SCHEMA, packet=pk, pass_number=2, name="concept_tag_retry"
                )
                answer = json.loads(result.raw_json)
            except (EngineError, ValueError) as exc:
                return {**t, "outcome": "error", "error": str(exc)}
            rec = {**t, "answer": answer, "usage": result.usage}
            if not answer["applies"]:
                return {**rec, "outcome": "withdrawn"}
            candidate = {
                "seg_id": t["seg_id"],
                "concept": t["concept"],
                "salience": t["salience"],
                "quote": answer["quote"],
                "lang": answer["field"],
            }
            try:
                checked = validate_row(candidate, segs, roster, allowed_ids={t["seg_id"]})
            except ValueError as exc:
                return {**rec, "outcome": "unresolved", "reason": str(exc)}
            return {**rec, "outcome": "retried_exact", "evidence": checked["evidence"]}

        results = await asyncio.gather(*(one(t) for t in todo))

    prov = {
        "engine": "luna",
        "model": MODELS["luna"],
        "prompt_id": "concept_tag_retry",
        "prompt_sha": prompt_sha,
        "run_id": run_id,
        "ts": dt.datetime.now(dt.UTC).isoformat(),
    }
    with AUDIT.open("w") as f:
        for r in results:
            f.write(json.dumps({**r, "prov": prov}, ensure_ascii=False) + "\n")
    with SLIM_RETRIED.open("w") as f:
        for r in results:
            if r["outcome"] == "retried_exact":
                ev = r["evidence"]
                f.write(
                    json.dumps(
                        {
                            "seg_id": r["seg_id"],
                            "concept": r["concept"],
                            "quote": ev["quote"],
                            "lang": ev["lang"],
                            "salience": r["salience"],
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
    # Near-miss tags the model now withdraws are removed from the re-validated input; the audit keeps them.
    withdrawn = {
        (r["seg_id"], r["concept"])
        for r in results
        if r["outcome"] == "withdrawn" and r["previous"] == "near"
    }
    revalidated = load(REVALIDATED)
    with SLIM_REVALIDATED.open("w") as f:
        for x in revalidated:
            if x["revalidation"]["class"] == "near" and (x["seg_id"], x["concept"]) in withdrawn:
                continue
            f.write(
                json.dumps(
                    {
                        "seg_id": x["seg_id"],
                        "concept": x["concept"],
                        "quote": x["quote"],
                        "lang": x["evidence"]["lang"],
                        "salience": x["salience"],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    table = collections.Counter((r["previous"], r["outcome"]) for r in results)
    for (previous, outcome), n in sorted(table.items()):
        print(f"{previous:>9} -> {outcome:<13} {n}")
    tokens = sum((r.get("usage") or {}).get("input_tokens", 0) for r in results)
    print(f"input tokens {tokens:,}; audit {AUDIT.relative_to(ROOT)};")
    print(f"accepted -> {SLIM_RETRIED.relative_to(ROOT)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    asyncio.run(run(ap.parse_args().dry_run))
