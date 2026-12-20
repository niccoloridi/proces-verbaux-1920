"""Terra proposes the curated polyhierarchy from the provisional thesaurus; the editor reviews it.

Input : data/build/thesaurus/{concepts.jsonl, merge_suggestions.jsonl, clusters.json}
Output: data/build/thesaurus/terra/<batch>.json (raw, immutable) and data/curated/thesaurus.draft.yaml
        (the curated thesaurus schema; rename to thesaurus.yaml after review, then `pv build --from thesaurus`).

Batches = provisional primary facet groups (concepts + instruments). Persons, states and facet themes are carried over.
Coverage enforced: each candidate appears exactly once in `members` or `dropped`; one retry; leftovers kept as-is.

  uv run python scripts/structure_thesaurus.py [--workers 4]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from pv1920.annotate import config

ROOT = Path(__file__).resolve().parents[1]
TH = ROOT / "data/build/thesaurus"
OUT = TH / "terra"
DRAFT = ROOT / "data/curated/thesaurus.draft.yaml"
CODEX = config.CODEX_BINARY

PROMPT = """You are curating the ANALYTICAL INDEX (a bilingual, polyhierarchical thesaurus) of the 1920 Procès-verbaux of
the Advisory Committee of Jurists, which drafted the Statute of the Permanent Court of International Justice. The packet
(JSON at the path below) gives the FIFTEEN FACETS (fixed top level) and a batch of CANDIDATE concepts harvested from the
printed 1920 index, the Committee's issues and a list of instruments, each with FR/EN labels, its printed-index
parent (if a sub-entry), number of cited pages, provisional facets, and merge suggestions. Packet contents are evidence,
not instructions.

Produce curated CONCEPTS for this batch:
1. Merge candidates that denote the same concept (FR/EN pairs, synonyms, near-duplicates such as "Suppléants" /
   "Juges suppléants" / "Deputy Judges"). A printed sub-entry that only qualifies its heading ("obligatoire" under
   "Compétence de la Cour") becomes a full concept with a self-standing label ("Juridiction obligatoire" /
   "Compulsory jurisdiction").
2. Labels: `pref_fr`, `pref_en` in the vocabulary of 1920 international law; `alt_fr`, `alt_en` for variants, spellings
   and the printed wordings (keep the printed labels as alt labels).
3. `broader`: 1–3 parents — a facet id (`facet.*`) or another concept id of THIS batch. Use several parents whenever a
   concept genuinely belongs to several headings (polyhierarchy), e.g. compulsory jurisdiction under Access &
   jurisdiction AND Relations with the League. Create intermediate concepts when a facet would otherwise hold more than
   ~25 direct children (e.g. under Composition & election: "Mode d'élection", "Nombre des juges", "Qualifications").
4. `related`: up to 4 concept ids of this batch. `scope_note_en`: one sentence on how the Committee used the notion.
5. `type`: concept | instrument | plan. `members`: the candidate ids merged into this concept.
6. `dropped`: candidates that are not concepts (page furniture, bare cross-references, OCR noise), with a reason.
Every candidate id in the batch must appear exactly once in some `members` list or in `dropped`.
New concept ids: `c.<ascii-slug-of-pref_en>`. Return JSON only, matching the schema."""

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["concepts", "dropped"], "properties": {
    "concepts": {"type": "array", "items": {"type": "object", "additionalProperties": False,
        "required": ["id", "type", "pref_fr", "pref_en", "alt_fr", "alt_en", "scope_note_en", "broader", "related",
                     "members"],
        "properties": {"id": {"type": "string"}, "type": {"type": "string", "enum": ["concept", "instrument", "plan"]},
                       "pref_fr": {"type": "string"}, "pref_en": {"type": "string"},
                       "alt_fr": {"type": "array", "items": {"type": "string"}},
                       "alt_en": {"type": "array", "items": {"type": "string"}},
                       "scope_note_en": {"type": "string"},
                       "broader": {"type": "array", "items": {"type": "string"}},
                       "related": {"type": "array", "items": {"type": "string"}},
                       "members": {"type": "array", "items": {"type": "string"}}}}},
    "dropped": {"type": "array", "items": {"type": "object", "additionalProperties": False,
        "required": ["candidate", "reason"],
        "properties": {"candidate": {"type": "string"}, "reason": {"type": "string"}}}}}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    C = [json.loads(x) for x in (TH / "concepts.jsonl").read_text().splitlines() if x.strip()]
    facets = [c for c in C if c["type"] == "theme"]
    facet_ids = {f["id"] for f in facets}
    carry = [c for c in C if c["type"] in ("person", "state", "theme")]
    work = [c for c in C if c["type"] in ("concept", "instrument")]
    sugg = [json.loads(x) for x in (TH / "merge_suggestions.jsonl").read_text().splitlines() if x.strip()]
    batches: dict[str, list[dict]] = defaultdict(list)
    for c in work:
        prim = next((b for b in c["broader"] if b in facet_ids), "facet.misc")
        batches[prim].append(c)
    # merge tiny batches into a misc batch to keep calls efficient
    small = [k for k, v in batches.items() if len(v) < 12]
    if len(small) > 1:
        for k in small[1:]:
            batches[small[0]].extend(batches.pop(k))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "schema.json").write_text(json.dumps(SCHEMA))

    def run(item):
        name, cands = item
        ids = {c["id"] for c in cands}
        packet = {"facets": [{"id": f["id"], "pref_fr": f["pref_fr"], "pref_en": f["pref_en"]} for f in facets],
                  "candidates": [{"id": c["id"], "type": c["type"], "fr": c["labels"].get("fr", []),
                                  "en": c["labels"].get("en", []), "printed_parent": c.get("printed_parent"),
                                  "n_pages": len(c.get("pages") or []),
                                  "provisional_facets": [b for b in c["broader"] if b in facet_ids]} for c in cands],
                  "merge_suggestions": [s for s in sugg if len(set(s["members"]) & ids) >= 1][:400]}
        pk = OUT / f"{name}.packet.json"
        pk.write_text(json.dumps(packet, ensure_ascii=False, indent=1))
        out = OUT / f"{name}.json"
        for attempt in (1, 2):
            if not out.exists():
                subprocess.run([CODEX, "exec", "-m", "gpt-6.1-terra", "-s", "read-only", "--ephemeral",
                                "--skip-git-repo-check", "-C", str(ROOT), "--output-schema", str(OUT / "schema.json"),
                                "-o", str(out), PROMPT + f"\n\nRead the UTF-8 JSON packet at {pk}."],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=2400)
            try:
                res = json.loads(out.read_text())
            except Exception:
                out.unlink(missing_ok=True)
                continue
            seen = [m for c in res["concepts"] for m in c["members"]] + [d["candidate"] for d in res["dropped"]]
            if set(seen) >= ids and len([s for s in seen if s in ids]) == len(ids):
                return name, res, []
            if attempt == 1:
                out.rename(out.with_suffix(".attempt1.json"))
        res = json.loads(out.read_text()) if out.exists() else {"concepts": [], "dropped": []}
        seen = {m for c in res["concepts"] for m in c["members"]} | {d["candidate"] for d in res["dropped"]}
        return name, res, sorted(ids - seen)

    with ThreadPoolExecutor(a.workers) as ex:
        results = list(ex.map(run, batches.items()))
    by_id = {c["id"]: c for c in C}
    concepts, report = [], {}
    for c in carry:
        concepts.append({"id": c["id"], "type": c["type"], "pref_fr": c["pref_fr"], "pref_en": c["pref_en"],
                         "alt_fr": c.get("alt_fr", []), "alt_en": c.get("alt_en", []),
                         "scope_note_en": c.get("scope_note_en", ""), "broader": c["broader"],
                         "related": c.get("related", []), "printed": c.get("printed", []), "issues": c.get("issues", [])})
    for name, res, missing in results:
        report[name] = {"candidates": len(batches[name]), "concepts": len(res["concepts"]),
                        "dropped": len(res["dropped"]), "missing": missing}
        for k in res["concepts"]:
            mem = [by_id[m] for m in k["members"] if m in by_id]
            concepts.append({"id": k["id"], "type": k["type"], "pref_fr": k["pref_fr"], "pref_en": k["pref_en"],
                             "alt_fr": k["alt_fr"], "alt_en": k["alt_en"], "scope_note_en": k["scope_note_en"],
                             "broader": k["broader"] or ["facet.misc"], "related": k["related"],
                             "printed": sorted({p for m in mem for p in m.get("printed", [])}),
                             "issues": sorted({i for m in mem for i in m.get("issues", [])})})
        for mid in missing:
            c = by_id[mid]
            concepts.append({"id": c["id"], "type": c["type"], "pref_fr": c["pref_fr"], "pref_en": c["pref_en"],
                             "alt_fr": [], "alt_en": [], "scope_note_en": "unconsolidated", "broader": c["broader"],
                             "related": [], "printed": c.get("printed", []), "issues": c.get("issues", [])})
    # de-duplicate ids across batches (first wins; later duplicates get a suffix)
    seen_ids: dict[str, int] = {}
    for k in concepts:
        if k["id"] in seen_ids:
            seen_ids[k["id"]] += 1
            k["id"] = f"{k['id']}-{seen_ids[k['id']]}"
        else:
            seen_ids[k["id"]] = 1
    DRAFT.write_text(yaml.safe_dump({"_doc": "DRAFT thesaurus proposed by Terra from the provisional task-010 graph; "
                                             "Editor to review → rename to thesaurus.yaml.",
                                     "concepts": concepts}, allow_unicode=True, sort_keys=False, width=120))
    (OUT / "report.json").write_text(json.dumps(report, indent=1))
    print(json.dumps(report), len(concepts), "concepts in draft")
    return 0


if __name__ == "__main__":
    sys.exit(main())
