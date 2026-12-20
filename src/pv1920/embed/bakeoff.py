"""Reproducible translation and gold PDF-page retrieval evaluation.

Run with HF_HUB_OFFLINE=1 .venv/bin/python -m pv1920.embed.bakeoff.
"""

import json
import statistics
import time
from datetime import UTC, datetime

import numpy as np
import yaml

from pv1920 import paths
from pv1920.embed.build import SEGMENTS, fingerprint
from pv1920.embed.build import run as build_vectors
from pv1920.embed.engine import BUILD, DEFAULT_MODEL, GeminiEmbed, MistralEmbed, get_engine
from pv1920.search.hybrid import matrix, search

GOLD = paths.ROOT / "data/curated/gold_queries.yaml"
TREE = paths.ROOT / "data/build/index/tree.json"


def translation(model_id=DEFAULT_MODEL):
    vectors, index = matrix(model_id)
    rows = {r["id"]: r for r in map(json.loads, SEGMENTS.read_text().splitlines())}
    groups = {}
    for i, entry in enumerate(index):
        row = rows[entry["seg_id"]]
        # Front matter/index have no meeting and are outside the same-meeting test.
        if row["meeting"] is not None:
            group = groups.setdefault(row["meeting"], {"fr": {}, "en": {}})
            group[entry["lang"]].setdefault(entry["seg_id"], []).append(i)
    scores, per_meeting, errors = [], [], []
    for meeting, group in sorted(groups.items()):
        fr, en = group["fr"], group["en"]
        candidates = list(en)
        if not candidates:
            continue
        en_flat = [i for sid in candidates for i in en[sid]]
        boundaries = np.cumsum([0] + [len(en[sid]) for sid in candidates])[:-1]
        en_vectors = vectors[en_flat]
        ranks = []
        for sid in fr:
            if sid not in en:
                continue
            similarities = np.max(vectors[fr[sid]] @ en_vectors.T, axis=0)
            pooled = np.maximum.reduceat(similarities, boundaries)
            order = np.argsort(-pooled, kind="stable")
            rank = int(np.flatnonzero(order == candidates.index(sid))[0]) + 1
            ranks.append(rank)
            if rank > 1 and len(errors) < 20:
                top = candidates[int(order[0])]
                errors.append(
                    {
                        "seg_id": sid,
                        "meeting": meeting,
                        "rank": rank,
                        "fr_text": rows[sid]["fr_text"][:240],
                        "expected_en": rows[sid]["en_text"][:240],
                        "top_seg_id": top,
                        "top_en": rows[top]["en_text"][:240],
                    }
                )
        if ranks:
            scores.extend(ranks)
            per_meeting.append(
                {
                    "meeting": meeting,
                    "pairs": len(ranks),
                    "top1_accuracy": sum(r == 1 for r in ranks) / len(ranks),
                    "mrr": sum(1 / r for r in ranks) / len(ranks),
                }
            )
    return {
        "pairs": len(scores),
        "top1_accuracy": sum(r == 1 for r in scores) / max(1, len(scores)),
        "mrr": sum(1 / r for r in scores) / max(1, len(scores)),
        "target_top1": 0.95,
        "tie_policy": "stable corpus order; duplicate headings count as distinct segments",
        "window_pooling": "maximum cosine over all FR and candidate EN windows",
        "scope": "bilingual segments with a meeting; front matter without a meeting is excluded",
        "error_examples": errors,
        "per_meeting": per_meeting,
    }


def result_pages(results):
    pages = set()
    for result in results:
        markers = result.get("page_markers") or []
        pages.update(marker["pdf"] for marker in markers)
        # Includes both endpoints of a merged segment even in older data without markers.
        pages.update(range(result["pdf_from"], result["pdf_to"] + 1))
    return pages


def gold(model_id=DEFAULT_MODEL):
    if not GOLD.exists():
        return {"status": "skipped (gold queries absent)"}
    queries = yaml.safe_load(GOLD.read_text())["queries"]
    nodes = {n["id"]: n for n in json.loads(TREE.read_text())}
    modes = {}
    for mode in ("exact", "semantic", "hybrid"):
        details = []
        for query in queries:
            node = nodes.get(query["node"])
            if node is None or not node["pages"]:
                raise ValueError(f"Gold node missing or without PDF pages: {query['node']}")
            relevant = set(node["pages"])
            # Language in gold labels the query text, not the corpus scope: evaluate
            # multilingual retrieval across both language matrices for every query.
            results = search(query["q"], mode, lang="both", k=10, model_id=model_id)
            retrieved = result_pages(results)
            overlap = relevant & retrieved
            details.append(
                {
                    **query,
                    "relevant_pdf_pages": sorted(relevant),
                    "retrieved_pdf_pages": sorted(retrieved),
                    "hit_at_10": int(bool(overlap)),
                    "page_recall_at_10": len(overlap) / len(relevant),
                    "hits": [r["seg_id"] for r in results],
                }
            )
        modes[mode] = {
            "queries": len(details),
            "hits_at_10": sum(d["hit_at_10"] for d in details),
            "hit_at_10": statistics.mean(d["hit_at_10"] for d in details),
            "page_recall_at_10": statistics.mean(d["page_recall_at_10"] for d in details),
            "details": details,
        }
    return {
        "status": "ok",
        "scope": "both languages; unfiltered; top 10 distinct segments",
        "relevance": "node.pages in tree.json are PDF pages; no printed-page offset",
        "aggregation": "macro mean per query; page recall counts distinct relevant PDF pages",
        "modes": modes,
    }


def latency(model_id=DEFAULT_MODEL):
    queries = [
        "optional clause compulsory jurisdiction",
        "sources du droit international",
        "election of judges",
        "compétence obligatoire",
        "international criminal court",
    ]
    # Warm the model/matrix, measure both unseen query embedding and repeated queries.
    search("warm up the multilingual search model", model_id=model_id, k=10)
    first, repeated = [], []
    for q in queries:
        start = time.perf_counter()
        search(q, model_id=model_id, k=10)
        first.append(1000 * (time.perf_counter() - start))
        start = time.perf_counter()
        search(q, model_id=model_id, k=10)
        repeated.append(1000 * (time.perf_counter() - start))
    return {
        "queries": queries,
        "warm_model_query_ms": first,
        "repeated_query_ms": repeated,
        "warm_model_median_ms": statistics.median(first),
        "repeated_median_ms": statistics.median(repeated),
        "target_ms": 300,
        "note": "Persistent text cache may already contain these queries on reruns.",
    }


def run(probe_apis=True):
    start = time.perf_counter()
    engines = [get_engine()]
    report = {
        "default_engine": DEFAULT_MODEL,
        "built_utc": datetime.now(UTC).isoformat(),
        "inputs": [fingerprint(SEGMENTS)],
        "engines": {},
    }
    for file in (GOLD, TREE, BUILD / "MODEL_READY"):
        if file.exists():
            report["inputs"].append(fingerprint(file))
    if probe_apis:
        for engine in (MistralEmbed(), GeminiEmbed()):
            try:
                engine.embed(["A multilingual retrieval probe."], "query")
            except RuntimeError as exc:
                report["engines"][engine.model_id] = {"status": "skipped (no network)", "reason": str(exc)}
            else:
                build_vectors(engine)
                engines.append(engine)
    for engine in engines:
        report["engines"][engine.model_id] = {
            "status": "ok",
            "translation": translation(engine.model_id),
            "gold": gold(engine.model_id),
            "latency": latency(engine.model_id),
        }
    report["seconds"] = time.perf_counter() - start
    BUILD.mkdir(parents=True, exist_ok=True)
    (BUILD / "bakeoff.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    lines = [
        "# Embedding and search bake-off",
        "",
        f"Default engine: `{DEFAULT_MODEL}`.",
        "",
        "Gold relevance uses the node’s PDF pages from `tree.json`, without a page offset. ",
        "All modes search both languages. Hit@10 is any relevant page in the first ten ",
        "distinct segments; page-recall@10 is the macro mean of distinct relevant pages ",
        "covered per query. Merged segments contribute all their source PDF pages.",
        "",
    ]
    for model, result in report["engines"].items():
        lines.extend([f"## {model}", ""])
        if result["status"] != "ok":
            lines.extend([f"{result['status']}: {result['reason']}", ""])
            continue
        tr = result["translation"]
        lines.extend(
            [
                f"Translation: {tr['pairs']:,} bilingual pairs; top-1 **{tr['top1_accuracy']:.4f}**, "
                f"MRR **{tr['mrr']:.4f}** (target top-1 ≥ 0.95).",
                "",
                "Stable corpus order breaks ties; repeated headings remain distinct pairs. ",
                "Long segments use maximum cosine over both source and candidate windows.",
                "",
            ]
        )
        if result["gold"]["status"] == "ok":
            lines.extend(["| Mode | Queries | Hit@10 | Page-recall@10 |", "|---|---:|---:|---:|"])
            for mode, metrics in result["gold"]["modes"].items():
                lines.append(
                    f"| {mode} | {metrics['queries']} | {metrics['hit_at_10']:.4f} "
                    f"({metrics['hits_at_10']}/{metrics['queries']}) | "
                    f"{metrics['page_recall_at_10']:.4f} |"
                )
            lines.append("")
        else:
            lines.extend([result["gold"]["status"], ""])
        bench = result["latency"]
        lines.extend(
            [
                f"Warm-model hybrid median: {bench['warm_model_median_ms']:.1f} ms; "
                f"repeated-query median: {bench['repeated_median_ms']:.1f} ms. "
                "Persistent embedding cache may be warm on reruns.",
                "",
            ]
        )
        if tr["top1_accuracy"] < 0.95:
            lines.extend(
                [
                    "The translation target was not reached. Repeated labels, headings, short ",
                    "fragments, OCR errors, and mismatched FR/EN paragraph boundaries remain ",
                    "in the evaluation; no pairs were silently removed to improve the score.",
                    "",
                ]
            )
    lines.extend(
        [
            "## Integration",
            "",
            "Mount `pv1920.server.routes_search.router`; call `embed.stage.run()` then ",
            "`search.stage.run()`; render `views/search.js` with `(root, state, api)`. ",
            "The view accepts optional `api.search(params)` and `api.similar(seg_id, params)` ",
            "and otherwise calls the mounted endpoints directly. ",
            "Rebuild the full-text index after the segment database is rebuilt.",
            "",
        ]
    )
    (BUILD / "bakeoff.md").write_text("\n".join(lines))
    return report


if __name__ == "__main__":
    result = run()
    print(
        json.dumps(
            {
                model: {key: value for key, value in metrics.items() if key != "gold"}
                for model, metrics in result["engines"].items()
            },
            indent=2,
        )
    )
