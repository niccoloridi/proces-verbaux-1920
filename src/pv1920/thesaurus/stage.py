"""Thesaurus: idempotent, offline build; only own products and SQLite tables are changed."""

import hashlib
import json
import sqlite3
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import yaml

from pv1920 import paths
from pv1920.embed.engine import DEFAULT_MODEL, LocalST, model_slug
from pv1920.search.hybrid import matrix

from . import candidates, cluster, facets, postings

OUTPUT = paths.ROOT / "data/build/thesaurus"
INDEX = paths.ROOT / "data/build/index"
CURATED = paths.ROOT / "data/curated/thesaurus.yaml"
ANNOTATIONS = paths.ROOT / "data/derived/annotations/concept_tags"


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def read_jsonl(file):
    return [json.loads(line) for line in file.read_text().splitlines() if line.strip()]


def write_jsonl(file, rows):
    file.write_text("".join(dumps(row) + "\n" for row in rows))


def validate(concepts):
    ids = [c["id"] for c in concepts]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate concept ids")
    by_id = {c["id"]: c for c in concepts}
    done, active = set(), set()

    def visit(cid):
        if cid in active:
            raise ValueError(f"Cycle in broader relations: {cid}")
        if cid in done:
            return
        active.add(cid)
        for target in by_id[cid].get("broader", []):
            if target not in by_id:
                raise ValueError(f"Unknown broader target: {target}")
            visit(target)
        active.remove(cid)
        done.add(cid)

    for c in concepts:
        if not c.get("pref_fr") and not c.get("pref_en"):
            raise ValueError(f"Concept without label: {c['id']}")
        visit(c["id"])
        for target in c.get("related", []):
            if target not in by_id:
                raise ValueError(f"Unknown related target: {target}")


def curated_concepts(rows, top):
    """Recognise root themes in the documented schema, which has no is_facet field."""
    concepts = [dict(c) for c in rows]
    existing = {c["id"] for c in concepts}
    default_ids = {c["id"] for c in top}
    root_themes = {c["id"] for c in concepts if c["type"] == "theme" and not c.get("broader")}
    referenced = {p for c in concepts for p in c.get("broader", [])}
    needed = referenced & default_ids if root_themes else default_ids
    concepts += [dict(c) for c in top if c["id"] in needed - existing]
    for c in concepts:
        if c["id"] in default_ids or c["id"] in root_themes:
            c["is_facet"] = True
        c.setdefault("status", "curated")
    return concepts


def provisional(harvested, top, vectors):
    concepts = [*harvested, *top]
    facet_vectors = vectors[len(harvested) :]
    for i, c in enumerate(harvested):
        scores = vectors[i] @ facet_vectors.T
        ranked = np.argsort(-scores)
        parents = [top[j]["id"] for j in ranked[:3] if scores[ranked[0]] - scores[j] <= 0.03]
        if c["type"] in ("person", "state", "instrument"):
            parents = [
                {"person": "facet.persons", "state": "facet.states", "instrument": "theme.instruments"}[
                    c["type"]
                ]
            ]
        # Preserve printed subentry context as an additional analytical parent.
        if c.get("printed_parent"):
            parents.append(c["printed_parent"])
        c["broader"] = list(dict.fromkeys(parents))
    concepts.append(
        {
            "id": "theme.instruments",
            "type": "theme",
            "pref_fr": "Instruments et projets",
            "pref_en": "Instruments and plans",
            "broader": ["facet.precedents", "facet.league"],
        }
    )
    for c in concepts:
        c["status"] = "provisional"
    return concepts


def prepare_segments(db):
    rows = [dict(r) for r in db.execute("SELECT * FROM segment ORDER BY ord")]
    segments, pages = {}, defaultdict(list)
    for s in rows:
        s["pdf_pages"] = sorted({s["pdf_from"], *[p["pdf"] for p in json.loads(s["page_markers"])]})
        s["texts"] = {lang: s.get(f"{lang}_text") or "" for lang in ("fr", "en", "full")}
        segments[s["id"]] = s
        if s["doc"] != "index":
            for pdf in s["pdf_pages"]:
                pages[pdf].append(s["id"])
    return segments, pages


def run() -> dict:
    started = time.perf_counter()
    segment_file = paths.ROOT / "data/build/segments/segments.jsonl"
    if not paths.DB.exists() or not segment_file.exists():
        raise FileNotFoundError("Run pv build before thesaurus")
    inputs = [
        INDEX / name
        for name in (
            "tree.json",
            "printed_fr.jsonl",
            "printed_en.jsonl",
            "align.jsonl",
            "postings_printed.jsonl",
        )
    ]
    inputs += [paths.CURATED / "issues.yaml", paths.CURATED / "roster.yaml", segment_file]
    tree = json.loads(inputs[0].read_text())
    issues = yaml.safe_load((paths.CURATED / "issues.yaml").read_text())["issues"]
    persons = yaml.safe_load((paths.CURATED / "roster.yaml").read_text())["persons"]
    harvested = candidates.harvest(tree, issues, persons)
    top = facets.concepts()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(f"{paths.DB.as_uri()}?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        segments, page_segments = prepare_segments(db)
    engine = LocalST(cache_dir=OUTPUT / "cache")
    segment_matrix, index = matrix()
    vector_folder = paths.ROOT / "data/build/embed" / model_slug(DEFAULT_MODEL)
    inputs += [vector_folder / "vectors.f16.npy", vector_folder / "index.json"]
    marker = paths.ROOT / "data/build/embed/MODEL_READY"
    if marker.exists():
        inputs.append(marker)
    vectors = cluster.evidence_vectors(
        [*harvested, *top], segments, page_segments, engine, segment_matrix, index
    )
    clusters, suggestions = cluster.cluster(harvested, vectors[: len(harvested)])
    if CURATED.exists():
        inputs.append(CURATED)
        concepts = curated_concepts(yaml.safe_load(CURATED.read_text())["concepts"], top)
    else:
        concepts = provisional(harvested, top, vectors)
    nodes = {n["id"]: n for n in tree}
    raw = {r["id"]: r for lang in ("fr", "en") for r in read_jsonl(INDEX / f"printed_{lang}.jsonl")}
    for c in concepts:
        c.setdefault("broader", [])
        c.setdefault("related", [])
        c.setdefault("alt_fr", [])
        c.setdefault("alt_en", [])
        c.setdefault(
            "scope_note_en", "Automatically assigned; awaiting curation." if not CURATED.exists() else ""
        )
        c.setdefault("issues", [])
        unknown = set(c.get("printed", [])) - nodes.keys()
        if unknown:
            raise ValueError(f"Unknown printed nodes: {sorted(unknown)}")
        c["pages"] = sorted({p for node in c.get("printed", []) for p in nodes[node]["pages"]})
        if c.get("person_id") is None and c["type"] == "person":
            matches = [p for p in persons if p["name"] in candidates.labels(c)]
            if matches:
                c["person_id"] = matches[0]["id"]
                c["alt_fr"] += matches[0].get("forms_fr", [])
                c["alt_en"] += matches[0].get("forms_en", [])
    validate(concepts)
    roots = {c["id"] for c in concepts if c.get("is_facet")}
    reachable = set(roots)
    while True:
        new = reachable | {c["id"] for c in concepts if set(c["broader"]) & reachable}
        if new == reachable:
            break
        reachable = new
    if len(reachable) != len(concepts):
        raise ValueError(
            f"Concepts unreachable from facets: {sorted({c['id'] for c in concepts} - reachable)}"
        )
    annotations = sorted(ANNOTATIONS.glob("*.p*.jsonl"))
    inputs += annotations
    direct, warnings = postings.build(concepts, segments, page_segments, annotations)
    schema = Path(__file__).with_name("schema.sql")
    with sqlite3.connect(paths.DB, timeout=60) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(schema.read_text())
        # Later stages reference these rows: check foreign keys at COMMIT (the same ids are reloaded).
        db.execute("BEGIN")
        db.execute("PRAGMA defer_foreign_keys=ON")
        for table in (
            "posting",
            "concept_printed",
            "concept_related",
            "concept_broader",
            "concept_fts",
            "concept",
        ):
            db.execute(f"DELETE FROM {table}")
        db.executemany(
            "INSERT INTO concept VALUES (?,?,?,?,?,?,?,?,?)",
            [
                (
                    c["id"],
                    c["type"],
                    c.get("pref_fr", ""),
                    c.get("pref_en", ""),
                    dumps(c["alt_fr"]),
                    dumps(c["alt_en"]),
                    c["scope_note_en"],
                    c["status"],
                    dumps(c),
                )
                for c in concepts
            ],
        )
        db.executemany(
            "INSERT INTO concept_fts VALUES (?,?,?,?,?,?)",
            [
                (
                    c["id"],
                    c.get("pref_fr", ""),
                    c.get("pref_en", ""),
                    " ".join(c["alt_fr"]),
                    " ".join(c["alt_en"]),
                    c["scope_note_en"],
                )
                for c in concepts
            ],
        )
        db.executemany(
            "INSERT INTO concept_broader VALUES (?,?)",
            [(c["id"], p) for c in concepts for p in dict.fromkeys(c["broader"])],
        )
        related = {(c["id"], p) for c in concepts for p in c["related"]}
        related |= {(b, a) for a, b in related}
        db.executemany("INSERT INTO concept_related VALUES (?,?)", sorted(related))
        db.executemany(
            "INSERT INTO concept_printed VALUES (?,?,?)",
            [
                (
                    c["id"],
                    nid,
                    dumps(
                        {
                            **nodes[nid],
                            "entries": [
                                raw[rid]
                                for rid in (nodes[nid].get("printed_fr_id"), nodes[nid].get("printed_en_id"))
                                if rid in raw
                            ],
                        }
                    ),
                )
                for c in concepts
                for nid in dict.fromkeys(c.get("printed", []))
            ],
        )
        db.executemany(
            "INSERT INTO posting VALUES (?,?,?,?,?)",
            [(p["concept"], p["seg_id"], p["source"], p["weight"], dumps(p["evidence"])) for p in direct],
        )
    nonfacets = [c for c in concepts if not c.get("is_facet")]
    summary = {
        "concepts": len(concepts),
        "by_type": dict(Counter(c["type"] for c in concepts)),
        "facets": len(roots),
        "printed_nodes": len(tree),
        "printed_assigned": len({n for c in concepts for n in c.get("printed", [])}),
        "postings": len(direct),
        "by_source": dict(Counter(p["source"] for p in direct)),
        "polyhierarchy_share": sum(len(c["broader"]) > 1 for c in nonfacets) / len(nonfacets),
        "clusters": {k: len(v) for k, v in clusters.items()},
        "merge_suggestions": len(suggestions),
        "rejected_annotations": len(warnings),
        "curated": CURATED.exists(),
    }
    for name, value in (("clusters", clusters), ("summary", summary)):
        (OUTPUT / f"{name}.json").write_text(dumps(value) + "\n")
    for name, value in (
        ("candidates", harvested),
        ("concepts", concepts),
        ("postings", direct),
        ("merge_suggestions", suggestions),
        ("warnings", warnings),
    ):
        write_jsonl(OUTPUT / f"{name}.jsonl", value)
    np.save(OUTPUT / "candidate_vectors.npy", vectors)
    inputs += [*Path(__file__).parent.glob("*.py"), schema]
    provenance = {
        "stage": "thesaurus",
        "build_utc": datetime.now(UTC).isoformat(),
        "model": DEFAULT_MODEL,
        "inputs": [
            {
                "path": str(p.relative_to(paths.ROOT)) if p.is_relative_to(paths.ROOT) else str(p),
                "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            }
            for p in inputs
        ],
        "counts": summary,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
    }
    (OUTPUT / "prov.json").write_text(dumps(provenance) + "\n")
    return summary


if __name__ == "__main__":
    print(dumps(run()))
