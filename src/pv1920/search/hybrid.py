"""Rank language pairs using BM25 and max-pooled window cosine similarity."""

import html
import json
import sqlite3
from functools import lru_cache
from threading import RLock

import numpy as np

from pv1920 import paths
from pv1920.embed.engine import BUILD, DEFAULT_MODEL, get_engine, model_slug, normalise
from pv1920.search.fts import filter_sql, lexical

_matrix_cache = {}
_matrix_lock = RLock()


def clear_cache():
    with _matrix_lock:
        _matrix_cache.clear()
    _query.cache_clear()


def matrix(model_id=DEFAULT_MODEL):
    folder = BUILD / model_slug(model_id)
    vector_file, index_file = folder / "vectors.f16.npy", folder / "index.json"
    signature = tuple((p.stat().st_mtime_ns, p.stat().st_size) for p in (vector_file, index_file))
    key = (str(folder), signature)
    with _matrix_lock:
        if key not in _matrix_cache:
            vectors = normalise(np.load(vector_file).astype(np.float32))
            index = json.loads(index_file.read_text())
            if len(vectors) != len(index):
                raise ValueError("Vector matrix and index have different lengths; rebuild embed")
            # Keep matrices for bake-off engines, discard obsolete revisions of this engine.
            for old in list(_matrix_cache):
                if old[0] == str(folder):
                    del _matrix_cache[old]
            _matrix_cache[key] = vectors, index
        return _matrix_cache[key]


@lru_cache(maxsize=512)
def _query(model_id: str, q: str):
    return get_engine(model_id).embed([q], "query")[0]


def _dense(q, lang, eligible, model_id=DEFAULT_MODEL, query_vector=None):
    vectors, index = matrix(model_id)
    query = query_vector if query_vector is not None else _query(model_id, q)
    similarities = vectors @ query
    # Max over windows AND languages before truncating: repeated short headers cannot
    # consume the entire candidate budget, and a long segment only receives one rank.
    best = {}
    for i, entry in enumerate(index):
        sid = entry["seg_id"]
        if sid in eligible and (lang == "both" or entry["lang"] == lang):
            best[sid] = max(best.get(sid, -float("inf")), float(similarities[i]))
    return sorted(best, key=lambda sid: (-best[sid], eligible[sid]["ord"]))[:200]


def _snippet(value: str) -> str:
    return html.escape(value or "").replace("\x01", "<mark>").replace("\x02", "</mark>")


def _results(eligible, ranks, snippets, k):
    ordered = sorted(
        ranks, key=lambda sid: (-sum(1 / (60 + r) for r in ranks[sid].values() if r), eligible[sid]["ord"])
    )[:k]
    results = []
    for sid in ordered:
        row = eligible[sid]
        result = {
            "seg_id": sid,
            "meeting": row["meeting"],
            "doc": row["doc"],
            "annex_id": row["annex_id"],
            "pdf_from": row["pdf_from"],
            "pdf_to": row["pdf_to"],
            "page_markers": json.loads(row["page_markers"]),
            "score": sum(1 / (60 + r) for r in ranks[sid].values() if r),
            "ranks": {leg: ranks[sid].get(leg) for leg in ("fts_fr", "fts_en", "dense")},
        }
        for lang in ("fr", "en"):
            result[f"snippet_{lang}"] = snippets.get((sid, lang), html.escape(row[f"{lang}_text"][:240]))
        results.append(result)
    return results


def _eligible(db, filters):
    suffix, params = filter_sql(filters)
    return {
        r["id"]: dict(r)
        for r in db.execute(
            "SELECT s.id,s.meeting,s.doc,s.annex_id,s.pdf_from,s.pdf_to,s.page_markers,s.ord,"
            "t.fr_text,t.en_text FROM segment s JOIN search_text t ON t.id=s.id WHERE 1=1" + suffix,
            params,
        )
    }


def search(q: str, mode="hybrid", lang="both", filters=None, k=50, *, model_id=DEFAULT_MODEL) -> list[dict]:
    if mode not in ("exact", "semantic", "hybrid") or lang not in ("fr", "en", "both"):
        raise ValueError("invalid search mode or language")
    if not 1 <= k <= 200:
        raise ValueError("k must be between 1 and 200")
    if not q.strip():
        return []
    if len(q) > 2000:
        raise ValueError("query is too long (maximum 2000 characters)")
    with sqlite3.connect(paths.DB, timeout=30) as db:
        db.row_factory = sqlite3.Row
        eligible = _eligible(db, filters)
        ranks, snippets = {}, {}
        # Quoted phrases always select the lexical path, even in semantic mode.
        quoted = '"' in q
        if mode != "semantic" or quoted:
            for scope in ("fr", "en") if lang == "both" else (lang,):
                for rank, hit in enumerate(lexical(db, q, scope, filters), 1):
                    sid = hit["id"]
                    ranks.setdefault(sid, {})[f"fts_{scope}"] = rank
                    snippets[sid, scope] = _snippet(hit["snippet"])
        if mode != "exact" and not quoted and eligible:
            for rank, sid in enumerate(_dense(q, lang, eligible, model_id), 1):
                ranks.setdefault(sid, {})["dense"] = rank
        return _results(eligible, ranks, snippets, k)


def more_like_this(seg_id: str, k=20, lang="both", filters=None, *, model_id=DEFAULT_MODEL) -> list[dict]:
    if lang not in ("fr", "en", "both") or not 1 <= k <= 200:
        raise ValueError("invalid language or k")
    with sqlite3.connect(paths.DB) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM segment WHERE id=?", (seg_id,)).fetchone():
            raise KeyError(seg_id)
        eligible = _eligible(db, filters)
    eligible.pop(seg_id, None)
    vectors, index = matrix(model_id)
    source = [
        i
        for i, entry in enumerate(index)
        if entry["seg_id"] == seg_id and (lang == "both" or entry["lang"] == lang)
    ]
    if not source:
        return []
    # Each source window is an example; max cosine preserves distinct topics in long rows.
    scores = np.max(vectors @ vectors[source].T, axis=1)
    best = {}
    for i, entry in enumerate(index):
        sid = entry["seg_id"]
        if sid in eligible and (lang == "both" or entry["lang"] == lang):
            best[sid] = max(best.get(sid, -float("inf")), float(scores[i]))
    ordered = sorted(best, key=lambda sid: (-best[sid], eligible[sid]["ord"]))[:200]
    ranks = {sid: {"dense": rank} for rank, sid in enumerate(ordered, 1)}
    return _results(eligible, ranks, {}, k)
