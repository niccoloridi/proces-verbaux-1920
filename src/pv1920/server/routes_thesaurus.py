"""Read-only thesaurus router. Mount router on the host FastAPI application."""

import html
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import contextmanager
from functools import cache

from fastapi import APIRouter, HTTPException, Query
from rapidfuzz.fuzz import WRatio

from pv1920 import paths
from pv1920.search import hybrid
from pv1920.thesaurus.candidates import fold, labels
from pv1920.thesaurus.stage import OUTPUT

router = APIRouter(prefix="/api/thesaurus", tags=["thesaurus"])


@contextmanager
def database():
    db = None
    try:
        db = sqlite3.connect(f"{paths.DB.as_uri()}?mode=ro", uri=True, timeout=30)
        db.row_factory = sqlite3.Row
        yield db
    except sqlite3.OperationalError as exc:
        raise HTTPException(503, "Thesaurus unavailable; run the thesaurus stage after pv build") from exc
    finally:
        if db:
            db.close()


def registry(db):
    return {r["id"]: json.loads(r["data"]) for r in db.execute("SELECT id,data FROM concept")}


def brief(c):
    return {k: c.get(k) for k in ("id", "type", "pref_fr", "pref_en", "status", "is_facet")}


def source_selection(include_printed, source):
    if source and source not in ("rule", "llm", "printed"):
        raise HTTPException(422, "source must be rule, llm or printed")
    return [source] if source else ["rule", "llm", "printed"] if include_printed else ["rule", "llm"]


def counts(db, concepts, sources):
    direct = defaultdict(set)
    marks = ",".join("?" for _ in sources)
    for r in db.execute(f"SELECT concept,seg_id FROM posting WHERE source IN ({marks})", sources):
        direct[r["concept"]].add(r["seg_id"])
    children = defaultdict(list)
    for c in concepts.values():
        for p in c["broader"]:
            children[p].append(c["id"])

    @cache
    def propagated(cid):
        return frozenset(direct[cid]).union(*(propagated(child) for child in children[cid]))

    return {
        cid: {"direct_count": len(direct[cid]), "propagated_count": len(propagated(cid))} for cid in concepts
    }


@router.get("/tree")
def tree(include_printed: bool = False, source: str | None = None):
    sources = source_selection(include_printed, source)
    with database() as db:
        concepts = registry(db)
        totals = counts(db, concepts, sources)
        children = defaultdict(list)
        for c in concepts.values():
            for p in c["broader"]:
                children[p].append(c["id"])

        def branch(cid, parent=None):
            c = concepts[cid]
            return {
                **brief(c),
                **totals[cid],
                "parent": parent,
                "also_under": [brief(concepts[p]) for p in c["broader"] if p != parent],
                "children": [branch(child, cid) for child in children[cid]],
            }

        return {
            "facets": [branch(cid) for cid, c in concepts.items() if c.get("is_facet")],
            "nodes": [{**brief(c), **totals[cid], "broader": c["broader"]} for cid, c in concepts.items()],
            "sources": sources,
        }


@router.get("/search")
def search(q: str = Query(default="", max_length=2000), passages: bool = True):
    if not q.strip():
        return {"concepts": [], "passages": []}
    with database() as db:
        concepts = registry(db)
        tokens = re.findall(r"\w+", q, flags=re.UNICODE)
        fts = set()
        if tokens:
            expression = " AND ".join('"' + token.replace('"', '""') + '"*' for token in tokens)
            fts = {
                r[0]
                for r in db.execute("SELECT id FROM concept_fts WHERE concept_fts MATCH ?", (expression,))
            }
        needle = fold(q.strip())
        ranked = []
        for c in concepts.values():
            score = max(WRatio(needle, fold(value)) for value in labels(c))
            if c["id"] in fts or score >= 72:
                ranked.append(
                    {
                        **brief(c),
                        "alt_fr": c["alt_fr"],
                        "alt_en": c["alt_en"],
                        "score": score + (100 if c["id"] in fts else 0),
                    }
                )
        ranked.sort(key=lambda row: (-row["score"], row["id"]))
    passage_hits, warning = [], None
    if passages:
        try:
            passage_hits = hybrid.search(q, k=5)
        except (FileNotFoundError, RuntimeError, sqlite3.OperationalError):
            # Label search remains usable during initial embedding/search setup.
            warning = "Passage search unavailable; build the search and embedding stages."
    return {"concepts": ranked[:50], "passages": passage_hits, "warning": warning}


def highlighted(text, evidence, lang):
    spans = sorted({(e["start"], e["end"]) for e in evidence if e.get("lang") == lang and "start" in e})
    merged = []
    for start, end in spans:
        if not (0 <= start < end <= len(text)):
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    chunks, cursor = [], 0
    for start, end in merged:
        chunks.extend([html.escape(text[cursor:start]), "<mark>", html.escape(text[start:end]), "</mark>"])
        cursor = end
    chunks.append(html.escape(text[cursor:]))
    return "".join(chunks)


@router.get("/concepts/{concept_id}")
def concept(
    concept_id: str, include_printed: bool = False, source: str | None = None, descendants: bool = False
):
    sources = source_selection(include_printed, source)
    with database() as db:
        concepts = registry(db)
        if concept_id not in concepts:
            raise HTTPException(404, "Concept not found")
        c = concepts[concept_id]
        totals = counts(db, concepts, sources)

        @cache
        def breadcrumbs(cid):
            parents = concepts[cid]["broader"]
            return (
                [[brief(concepts[cid])]]
                if not parents
                else [[*path, brief(concepts[cid])] for p in parents for path in breadcrumbs(p)]
            )

        wanted = {concept_id}
        if descendants:
            while True:
                new = wanted | {cid for cid, item in concepts.items() if set(item["broader"]) & wanted}
                if new == wanted:
                    break
                wanted = new
        marks = ",".join("?" for _ in wanted)
        source_marks = ",".join("?" for _ in sources)
        rows = db.execute(
            f"SELECT p.*,s.meeting,s.doc,s.ord,s.pdf_from,s.printed_from,s.fr_text,s.en_text,s.full_text "
            f"FROM posting p JOIN segment s ON s.id=p.seg_id WHERE p.concept IN ({marks}) "
            f"AND p.source IN ({source_marks}) ORDER BY s.ord,p.source",
            [*sorted(wanted), *sources],
        ).fetchall()
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        speakers = {}
        if {"turn", "turn_segment"} <= tables:
            has_person = "person" in tables
            sql = "SELECT ts.seg_id,t.speaker_id,t.conf"
            sql += ",p.name,p.role" if has_person else ",t.speaker_id AS name,NULL AS role"
            sql += " FROM turn_segment ts JOIN turn t ON t.id=ts.turn_id"
            if has_person:
                sql += " LEFT JOIN person p ON p.id=t.speaker_id"
            speakers = {r["seg_id"]: dict(r) for r in db.execute(sql)}
        passages = {}
        for row in rows:
            sid = row["seg_id"]
            if sid not in passages:
                passages[sid] = {
                    "seg_id": sid,
                    "meeting": row["meeting"],
                    "doc": row["doc"],
                    "pdf": row["pdf_from"],
                    "printed": row["printed_from"],
                    "texts": {lang: row[f"{lang}_text"] or "" for lang in ("fr", "en", "full")},
                    "speaker": speakers.get(sid),
                    "sources": [],
                    "evidence": [],
                }
            passages[sid]["evidence"].append(
                {
                    "concept": row["concept"],
                    "source": row["source"],
                    "weight": row["weight"],
                    **json.loads(row["evidence"]),
                }
            )
            if row["source"] not in passages[sid]["sources"]:
                passages[sid]["sources"].append(row["source"])
        groups, histogram, members = defaultdict(list), Counter(), Counter()
        for p in passages.values():
            p["highlighted"] = {
                lang: highlighted(text, p["evidence"], lang) for lang, text in p["texts"].items()
            }
            groups[p["meeting"] if p["meeting"] is not None else p["doc"]].append(p)
            histogram[p["meeting"]] += 1
            speaker = p["speaker"]
            if speaker and speaker["speaker_id"] and speaker.get("role") in (None, "member"):
                members[speaker["speaker_id"], speaker["name"]] += 1
        related_ids = [
            r[0] for r in db.execute("SELECT related FROM concept_related WHERE child=?", (concept_id,))
        ]
        return {
            **c,
            **totals[concept_id],
            "breadcrumb_paths": breadcrumbs(concept_id),
            "broader": [brief(concepts[p]) for p in c["broader"]],
            "narrower": [brief(item) for item in concepts.values() if concept_id in item["broader"]],
            "related": [brief(concepts[p]) for p in related_ids],
            "printed_entries": [
                json.loads(r[0])
                for r in db.execute("SELECT data FROM concept_printed WHERE concept=?", (concept_id,))
            ],
            "groups": [
                {"meeting": key if isinstance(key, int) else None, "section": str(key), "passages": value}
                for key, value in groups.items()
            ],
            "histogram": [{"meeting": n, "count": histogram[n]} for n in range(1, 36)],
            "members": [
                {"id": pid, "name": name, "count": count} for (pid, name), count in members.most_common()
            ],
            "passage_count": len(passages),
            "sources": sources,
            "includes_descendants": descendants,
        }


@router.get("/clusters")
def clusters():
    try:
        return {
            "clusters": json.loads((OUTPUT / "clusters.json").read_text()),
            "merge_suggestions": [
                json.loads(line) for line in (OUTPUT / "merge_suggestions.jsonl").read_text().splitlines()
            ],
        }
    except FileNotFoundError as exc:
        raise HTTPException(503, "Run the thesaurus stage to build clustering products") from exc
