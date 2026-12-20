"""Lineage build, independent of the provisions build: python -m pv1920.provisions.lineage_stage."""

import hashlib
import json
import sqlite3
import time
from collections import Counter
from datetime import UTC, datetime

from pv1920 import paths
from pv1920.embed.engine import get_engine

from .diff import diff, reconstruct
from .lineage import ACCEPTED, build_lineages, infer
from .match import Scorer

OUTPUT = paths.ROOT / "data/build/provisions"
DECISIONS = paths.ROOT / "data/curated/lineage_decisions.jsonl"
SCHEMA = '''
CREATE TABLE IF NOT EXISTS lineage (
 id TEXT PRIMARY KEY, label_fr TEXT NOT NULL, label_en TEXT NOT NULL,
 statute_art TEXT, status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lineage_edge (
 from_ver TEXT NOT NULL REFERENCES provision_version(id),
 to_ver TEXT NOT NULL REFERENCES provision_version(id), relation TEXT NOT NULL,
 score REAL NOT NULL, cos REAL NOT NULL, tok REAL NOT NULL, "order" REAL NOT NULL,
 cue_id TEXT, status TEXT NOT NULL CHECK(status IN ('auto','confirmed','rejected','review')),
 PRIMARY KEY(from_ver,to_ver)
);
CREATE TABLE IF NOT EXISTS lineage_member (
 lineage_id TEXT NOT NULL REFERENCES lineage(id),
 version_id TEXT NOT NULL REFERENCES provision_version(id), stage TEXT NOT NULL,
 PRIMARY KEY(lineage_id,version_id)
);
CREATE INDEX IF NOT EXISTS lineage_edge_target ON lineage_edge(to_ver);
CREATE INDEX IF NOT EXISTS lineage_member_version ON lineage_member(version_id);
'''


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run() -> dict:
    started = time.perf_counter()
    with sqlite3.connect(f"{paths.DB.as_uri()}?mode=ro", uri=True) as connection:
        versions = [json.loads(r[0]) for r in connection.execute(
            "SELECT data FROM provision_version ORDER BY ord")]
        cues = [json.loads(r[0]) for r in connection.execute("SELECT data FROM provision_cue ORDER BY id")]
    if not versions:
        raise ValueError("Provision versions required (run the provisions stage)")
    inputs = [OUTPUT / f"{name}.jsonl" for name in ("versions", "texts", "cues", "m31_ledger")]
    inputs.append(paths.ROOT / "data/build/segments/segments.jsonl")
    decisions = read_jsonl(DECISIONS) if DECISIONS.exists() else []
    if DECISIONS.exists():
        inputs.append(DECISIONS)
    engine = get_engine()
    scorer = Scorer(versions, engine)
    edges, cue_audit = infer(versions, cues, scorer, decisions)
    lineages, members = build_lineages(versions, edges)
    by_id = {v["id"]: v for v in versions}
    # Verify every persisted edge's bilingual diff in both directions on every build.
    for edge in edges:
        for lang in ("fr", "en"):
            old, new = by_id[edge["from_ver"]][lang], by_id[edge["to_ver"]][lang]
            ops = diff(old, new)
            assert reconstruct(ops) == new and reconstruct(ops, target=False) == old
    membership = Counter(m["version_id"] for m in members)
    assert all(membership[v["id"]] == 1 for v in versions if v["stage"] in {"S3", "S4"})
    assert all(membership[v["id"]] >= 1 for v in versions)
    review = [e for e in edges if e["status"] == "review"]
    final_edges = [e for e in edges if by_id[e["from_ver"]]["stage"] == "S4" and
                   by_id[e["to_ver"]]["stage"] == "S5" and e["status"] in ACCEPTED]
    precision = sum(e["cos"] >= .8 for e in final_edges) / len(final_edges) if final_edges else None
    summary = {"versions": len(versions), "lineages": len(lineages), "members": len(members),
               "edges": len(edges),
               "per_status": dict(sorted(Counter(item["status"] for item in lineages).items())),
               "edge_status": dict(sorted(Counter(e["status"] for e in edges).items())),
               "review_edges": len(review), "s4_s5_edges": len(final_edges),
               "precision_proxy": precision, "decisions_replayed": len(decisions),
               "cues": dict(sorted(Counter(c["status"] for c in cue_audit).items()))}
    provenance = {"stage": "provisions_lineage", "model": engine.model_id,
                  "build_utc": datetime.now(UTC).isoformat(),
                  "inputs": [{"path": str(p.relative_to(paths.ROOT)),
                              "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in inputs],
                  "table_snapshots_sha256": {
                      "provision_version": hashlib.sha256(dumps(versions).encode()).hexdigest(),
                      "provision_cue": hashlib.sha256(dumps(cues).encode()).hexdigest()},
                  "counts": summary, "elapsed_seconds": round(time.perf_counter() - started, 3)}
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(paths.DB, timeout=60) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript(SCHEMA)
        # Later stages reference these rows: check foreign keys at COMMIT (the same ids are reloaded).
        connection.execute("BEGIN")
        connection.execute("PRAGMA defer_foreign_keys=ON")
        for table in ("lineage_member", "lineage_edge", "lineage"):
            connection.execute(f"DELETE FROM {table}")
        connection.executemany("INSERT INTO lineage VALUES (?,?,?,?,?)", [
            tuple(item[k] for k in ("id", "label_fr", "label_en", "statute_art", "status"))
            for item in lineages])
        connection.executemany("INSERT INTO lineage_edge VALUES (?,?,?,?,?,?,?,?,?)", [
            tuple(e[k] for k in ("from_ver", "to_ver", "relation", "score", "cos", "tok", "order",
                                "cue_id", "status")) for e in edges])
        connection.executemany("INSERT INTO lineage_member VALUES (?,?,?)", [
            (m["lineage_id"], m["version_id"], m["stage"]) for m in members])
    report = {**summary, "review": review, "cue_audit": cue_audit,
              "decisions": decisions, "provenance": provenance,
              "limitations": ["Content matches are provisional until editorial sign-off.",
                              "Debate links are possible references from stage-window regex matching.",
                              "Labels use source first words; editorial labels are pending.",
                              "S5 uses the Series D 1926 edition; 1920 collation remains editorial.",
                              "Canonical draft membership is unique; split/merge edges can cross lineages."]}
    (OUTPUT / "lineage_report.json").write_text(dumps(report) + "\n", encoding="utf-8")
    (OUTPUT / "review_queue.jsonl").write_text("".join(dumps(e) + "\n" for e in review), encoding="utf-8")
    # The provisions build owns prov.json. A dedicated sidecar preserves its extraction provenance.
    (OUTPUT / "lineage_prov.json").write_text(dumps(provenance) + "\n", encoding="utf-8")
    markdown = ["# Provision lineage report", "", f"Model: {engine.model_id}", "",
                "```json", json.dumps(summary, indent=2, ensure_ascii=False), "```", "",
                "Precision proxy: share of accepted S4 → S5 edges with French cosine ≥ 0.8; "
                "this is not measured historical precision.", "", "## Review edges", "",
                "| From | To | Relation | Score | Cosine |", "|---|---|---|---:|---:|"]
    markdown.extend(f"| {e['from_ver']} | {e['to_ver']} | {e['relation']} | {e['score']:.4f} | "
                    f"{e['cos']:.4f} |" for e in review)
    markdown.extend(["", "## Limitations", "", *[f"- {s}" for s in report["limitations"]], "",
                     "The dedicated lineage_prov.json preserves the provisions build's prov.json.",
                     "No shared CLI, router registration, API helpers or stylesheets were changed.", "",
                     "## Integration and editorial review", "",
                     "- Run `.venv/bin/python -m pv1920.provisions.lineage_stage` after the provisions stage; "
                     "`run()` is the stage hook.",
                     "- The existing provision router/view mounts serve the new endpoints "
                     "and Statute-first landing.",
                     "- Optional API helpers: `provisions.statute()`, `provisions.lineages()`, "
                     "and `provisions.lineage(id)`; the view has a fetch fallback.",
                     "- Review all queued edges and the intermediate-number cue resolutions before sign-off.",
                     "- Article labels and the 1920/1926 Statute collation remain editorial work."])
    (OUTPUT / "lineage_report.md").write_text("\n".join(markdown) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    print(dumps(run()))
