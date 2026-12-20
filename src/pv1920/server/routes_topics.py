"""Topic tree (interim v0): the printed Index analytique of 1920 as a browsable tree with passages.

Data: data/build/index/{tree.json, printed_fr.jsonl, printed_en.jsonl} (printed index). Passages = segments on the node's pages
(page-granular, as printed); computed thesaurus postings refine this to segment level with evidence.
"""
from __future__ import annotations

import json
from contextlib import closing
from functools import lru_cache

from fastapi import APIRouter, HTTPException

from pv1920 import paths
from pv1920.db.load import connect

INDEX = paths.BUILD / "index"
router = APIRouter(prefix="/api/topics")


@lru_cache(maxsize=1)
def _tree() -> tuple[dict, dict]:
    nodes = json.loads((INDEX / "tree.json").read_text())
    by_id = {n["id"]: n for n in nodes}
    printed = {}
    for lang in ("fr", "en"):
        f = INDEX / f"printed_{lang}.jsonl"
        if f.exists():
            for line in f.read_text().splitlines():
                if line.strip():
                    r = json.loads(line)
                    printed[r["id"]] = r
    return by_id, printed


def _subtree_pages(by_id: dict, node_id: str) -> set[int]:
    pages = set(by_id[node_id].get("pages") or [])
    for n in by_id.values():
        if n.get("parent") == node_id:
            pages |= _subtree_pages(by_id, n["id"])
    return pages


@router.get("/tree")
def tree():
    by_id, _ = _tree()
    return [{k: n.get(k) for k in ("id", "parent", "label_fr", "label_en", "type", "n_pages", "see")}
            for n in by_id.values()]


@router.get("/{node_id}")
def node(node_id: str):
    by_id, printed = _tree()
    n = by_id.get(node_id)
    if n is None:
        raise HTTPException(404, "Topic not found")
    pages = sorted(_subtree_pages(by_id, node_id))
    children = [c for c in by_id.values() if c.get("parent") == node_id]
    entries = [printed[i] for i in (n.get("printed_fr_id"), n.get("printed_en_id")) if i and i in printed]
    passages = []
    if pages:
        with closing(connect(paths.DB)) as con:
            marks = ",".join("?" * len(pages))
            rows = con.execute(
                f"SELECT id, meeting, doc, pdf_from, pdf_to, printed_from, kind, fr_text, en_text, full_text "
                f"FROM segment WHERE pdf_from IN ({marks}) AND doc != 'index' ORDER BY pdf_from, ord", pages)
            for r in rows:
                r = dict(r)
                if r["kind"] == "title" and len((r["fr_text"] or r["full_text"] or "")) < 40:
                    continue
                passages.append({"seg_id": r["id"], "meeting": r["meeting"], "doc": r["doc"], "pdf": r["pdf_from"],
                                 "printed": r["printed_from"],
                                 "fr": (r["fr_text"] or r["full_text"] or "")[:420],
                                 "en": (r["en_text"] or "")[:420]})
    return {**{k: n.get(k) for k in ("id", "parent", "label_fr", "label_en", "type", "n_pages")},
            "path": _path(by_id, node_id),
            "see": [{"id": s, "label_fr": by_id[s]["label_fr"], "label_en": by_id[s].get("label_en")}
                    for s in n.get("see") or [] if s in by_id],
            "children": [{"id": c["id"], "label_fr": c["label_fr"], "label_en": c.get("label_en"),
                          "n_pages": c.get("n_pages")} for c in children],
            "printed": [{"lang": e["lang"], "raw": e["raw"],
                         "refs": [{"printed": x["printed"], "pdf": x["pdf"], "flags": x["flags"]} for x in e["refs"]]}
                        for e in entries],
            "pages": pages, "passages": passages}


def _path(by_id: dict, node_id: str) -> list[dict]:
    out, cur = [], by_id.get(node_id)
    while cur:
        out.append({"id": cur["id"], "label_fr": cur["label_fr"], "label_en": cur.get("label_en")})
        cur = by_id.get(cur.get("parent")) if cur.get("parent") else None
    return out[::-1]
