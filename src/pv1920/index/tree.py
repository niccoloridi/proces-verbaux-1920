"""Page-set alignment and a bilingual adjacency-list topic tree.

Primary heading assignments are one-to-one, followed by assignments of children
within those heading pairs. Consolidated entries may then align across levels;
these are explicitly marked, retain their true Jaccard score, and do not move
French entries out of their printed hierarchy. English-only entries survive.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

from rapidfuzz import fuzz
from scipy.optimize import linear_sum_assignment

from pv1920.index.printed import Record


def slug(label: str) -> str:
    label = unicodedata.normalize("NFKD", label.replace("œ", "oe").replace("Œ", "Oe"))
    return re.sub(r"[^a-z0-9]+", "-", label.encode("ascii", "ignore").decode().lower()).strip("-") or "entry"


def parent_id(record: Record) -> str | None:
    return record["id"].rsplit(".", 1)[0] if record["id"].count(".") > 1 else None


def page_set(record: Record) -> set[int]:
    return {r["printed"] for r in record["refs"]}


def aggregate_pages(records: list[Record]) -> dict[str, set[int]]:
    pages = {r["id"]: page_set(r) for r in records}
    for record in records:
        if parent_id(record):
            pages[parent_id(record)].update(pages[record["id"]])
    return pages


def jaccard(left: set[int], right: set[int]) -> float:
    return len(left & right) / len(left | right) if left or right else 0.0


def _label(record: Record) -> str:
    return record["sub"] or record["heading"]


def _compatible(fr: Record, en: Record) -> bool:
    if fr["article_ref"] or en["article_ref"]:
        return fr["article_ref"] == en["article_ref"]
    return True


def _assign(fr: list[Record], en: list[Record], fp: dict, ep: dict, level: str) -> list[Record]:
    if not fr or not en:
        return []
    weights = []
    for i, f in enumerate(fr):
        row = []
        for k, e in enumerate(en):
            left = page_set(f) if level == "heading" and page_set(f) and page_set(e) else fp[f["id"]]
            right = page_set(e) if level == "heading" and page_set(f) and page_set(e) else ep[e["id"]]
            score = jaccard(left, right) if _compatible(f, e) else 0
            lexical = fuzz.ratio(slug(_label(f)), slug(_label(e))) / 100
            order = 1 - abs(i / len(fr) - k / len(en))
            row.append(score + lexical * 0.03 + order * 0.01 if score >= 0.6 else 0)
        weights.append(row)
    fi, ei = linear_sum_assignment(weights, maximize=True)
    return [
        {
            "fr_id": fr[i]["id"],
            "en_id": en[k]["id"],
            "level": level,
            "method": "page_jaccard_order",
            "jaccard": jaccard(
                page_set(fr[i])
                if level == "heading" and page_set(fr[i]) and page_set(en[k])
                else fp[fr[i]["id"]],
                page_set(en[k])
                if level == "heading" and page_set(fr[i]) and page_set(en[k])
                else ep[en[k]["id"]],
            ),
        }
        for i, k in zip(fi, ei, strict=True)
        if weights[i][k] > 0
    ]


def align_entries(fr: list[Record], en: list[Record]) -> tuple[list[Record], dict]:
    fp, ep = aggregate_pages(fr), aggregate_pages(en)
    fr_heads = [r for r in fr if not parent_id(r)]
    en_heads = [r for r in en if not parent_id(r)]
    pairs = _assign(fr_heads, en_heads, fp, ep, "heading")
    # Child assignment uses direct page sets; parent context disambiguates the
    # many article entries sharing the same page (and preserves article parts).
    direct_fr = {r["id"]: page_set(r) for r in fr}
    direct_en = {r["id"]: page_set(r) for r in en}
    for pair in pairs.copy():
        fc = [r for r in fr if parent_id(r) == pair["fr_id"]]
        ec = [r for r in en if parent_id(r) == pair["en_id"]]
        pairs.extend(_assign(fc, ec, direct_fr, direct_en, "sub"))
    # Some French headings are English sub-entries (Procedure, Conventions,
    # Synopsis); conversely some English headings are French sub-entries.
    used_f = {p["fr_id"] for p in pairs}
    used_e = {p["en_id"] for p in pairs}
    remaining_f = [r for r in fr if r["id"] not in used_f]
    remaining_e = [r for r in en if r["id"] not in used_e]
    extra = _assign(remaining_f, remaining_e, direct_fr, direct_en, "cross_level")
    pairs.extend(extra)
    used_f.update(p["fr_id"] for p in extra)
    used_e.update(p["en_id"] for p in extra)
    # Reuse an English entry only for a demonstrable consolidation/duplicate:
    # the French parent already matches its English parent, or one side is a
    # heading and the other a sub-entry. Never infer a page match below 0.6.
    parent_pairs = {p["fr_id"]: p["en_id"] for p in pairs}
    for f in fr:
        if f["id"] in used_f or not page_set(f):
            continue
        options = []
        for e in en:
            if not _compatible(f, e):
                continue
            scoped = parent_pairs.get(parent_id(f)) == parent_id(e) and parent_id(f) is not None
            cross_level = bool(parent_id(f)) != bool(parent_id(e))
            score = jaccard(page_set(f), page_set(e))
            if score >= 0.6 and (scoped or cross_level):
                options.append((score, fuzz.ratio(slug(_label(f)), slug(_label(e))), e["id"]))
        if options:
            score, _, identifier = max(options)
            pairs.append(
                {
                    "fr_id": f["id"],
                    "en_id": identifier,
                    "level": "consolidated",
                    "method": "page_jaccard_order",
                    "jaccard": score,
                }
            )
            used_f.add(f["id"])
            used_e.add(identifier)

    # Reference-only aliases have no direct page set. Compare the expanded
    # pages of their resolved printed targets, with a separately named method.
    def alias_pages(records):
        by_id = {r["id"]: r for r in records}
        children = defaultdict(list)
        for r in records:
            if parent_id(r):
                children[parent_id(r)].append(r["id"])

        def expand(identifier, seen):
            if identifier in seen:
                return set()
            seen = seen | {identifier}
            r = by_id[identifier]
            result = page_set(r)
            for child in children[identifier]:
                result.update(expand(child, seen))
            for raw in r["see"]:
                for target in resolve_target(raw, records):
                    if target != identifier:
                        result.update(expand(target, seen))
            return result

        return {r["id"]: expand(r["id"], set()) for r in records}

    afp, aep = alias_pages(fr), alias_pages(en)
    alias_f = [r for r in fr if r["id"] not in used_f and not fp[r["id"]]]
    alias_e = [r for r in en if r["id"] not in used_e and not ep[r["id"]]]
    aliases = _assign(alias_f, alias_e, afp, aep, "alias")
    for pair in aliases:
        pair["method"] = "see_page_jaccard_order"
    pairs.extend(aliases)
    used_f.update(p["fr_id"] for p in aliases)
    used_e.update(p["en_id"] for p in aliases)
    return sorted(pairs, key=lambda p: p["fr_id"]), {"fr_pages": fp, "en_pages": ep}


def target_parts(raw: str) -> list[str]:
    """Split compound cues; naval-commission and naval-conference labels stay whole."""
    raw = re.sub(r"^(?:also|aussi)\s+", "", raw, flags=re.I)
    if (
        re.search(r"\b(?:Militaire|Military|Naval|Navale|Préface|preface)\b", raw, re.I)
        or raw == "Character, Legal"
    ):
        return [raw]
    return [
        s.strip(" .;:")
        for s in re.split(r"\s*(?:;|—|,|\band\b|\bet\b|\balso\b|\baussi\b)\s*", raw)
        if s.strip(" .;:") and s.strip(" .;:").lower() != "etc"
    ]


def _key(label: str) -> str:
    # Mild plural normalisation is needed for printed 'Conventions',
    # 'Indemnités', and 'Salary' -> 'Salaries'; no semantic thesaurus is used.
    words = slug(label).split("-")
    return "-".join(
        w[:-3] + "y" if w.endswith("ies") else w[:-1] if w.endswith("s") and len(w) > 3 else w for w in words
    )


def resolve_target(raw: str, records: list[Record]) -> list[str]:
    """Resolve printed cues to headings first, using RapidFuzz scores >=90.

    Full and unqualified labels, plural normalisation, and token comparison
    support abbreviated cues. Prefix agreement and entries with explicit pages
    break ties before considering sublabels, avoiding incidental mentions in
    person-entry prose and circular aliases.
    """

    def lookup(target: str) -> list[str]:
        key = _key(target)
        candidates = []
        for record in records:
            label = _label(record)
            variants = [label, re.sub(r"\([^()]*\)", "", label)]
            ranked = []
            for variant in variants:
                variant = _key(variant)
                if not variant:
                    continue
                query_words = set(key.split("-"))
                label_words = set(variant.split("-"))
                score = fuzz.ratio(key, variant)
                if query_words <= label_words:
                    score = max(
                        score,
                        fuzz.WRatio(key, variant),
                        fuzz.token_set_ratio(key.replace("-", " "), variant.replace("-", " ")),
                    )
                prefix = variant == key or variant.startswith(key + "-")
                original = slug(label)
                original_key = slug(target)
                exact = original == original_key
                literal_prefix = original.startswith(original_key + "-")
                ranked.append((score, exact, literal_prefix, prefix))
            if not ranked:
                continue
            score, exact, literal_prefix, prefix = max(ranked)
            if score >= 90:
                candidates.append(
                    (
                        parent_id(record) is None,
                        exact,
                        literal_prefix,
                        prefix,
                        score,
                        bool(record["refs"]),
                        record["id"],
                    )
                )
        if not candidates:
            return []
        # The heading namespace takes priority over incidental sublabel words.
        best = max(c[:-1] for c in candidates)
        return [c[-1] for c in candidates if c[:-1] == best]

    return list(dict.fromkeys(identifier for target in target_parts(raw) for identifier in lookup(target)))


def build_tree(fr: list[Record], en: list[Record], pairs: list[Record]) -> tuple[list[Record], list[Record]]:
    en_by_id = {r["id"]: r for r in en}
    mapping: dict[str, str] = {}
    nodes: list[Record] = []
    pair_map = {p["fr_id"]: p["en_id"] for p in pairs}
    used: set[str] = set()

    def make_node(record: Record, translation: Record | None, lang: str):
        parent = mapping.get(parent_id(record))
        identifier = (parent + "." if parent else "t.") + slug(_label(record))
        base = identifier
        suffix = 2
        while identifier in used:
            identifier = f"{base}-{suffix}"
            suffix += 1
        used.add(identifier)
        mapping[record["id"]] = identifier
        if translation:
            mapping.setdefault(translation["id"], identifier)
        node = {
            "id": identifier,
            "parent": parent,
            "label_fr": _label(record) if lang == "fr" else None,
            "label_en": _label(translation) if translation else (_label(record) if lang == "en" else None),
            "type": "article" if record["article_ref"] else ("sub" if parent else "heading"),
            "printed_fr_id": record["id"] if lang == "fr" else None,
            "printed_en_id": translation["id"] if translation else (record["id"] if lang == "en" else None),
            "pages": sorted(
                {r["pdf"] for r in record["refs"]}
                | ({r["pdf"] for r in translation["refs"]} if translation else set())
            ),
            "see": [],
            "n_pages": 0,
        }
        nodes.append(node)

    for record in fr:
        make_node(record, en_by_id.get(pair_map.get(record["id"])), "fr")
    for record in en:
        if record["id"] not in mapping:
            make_node(record, None, "en")
    by_id = {n["id"]: n for n in nodes}
    unresolved = []
    for record in fr + en:
        node = by_id[mapping[record["id"]]]
        language_records = fr if record["lang"] == "fr" else en
        for raw in record["see"]:
            # Resolve each component separately so a partially resolved compound
            # target remains visible in the unresolved report.
            targets = target_parts(raw)
            for target in targets:
                resolved = resolve_target(target, language_records)
                if not resolved:
                    unresolved.append(
                        {
                            "term_id": node["id"],
                            "printed_id": record["id"],
                            "lang": record["lang"],
                            "raw": raw,
                            "target": target,
                        }
                    )
                node["see"].extend(mapping[r] for r in resolved if mapping[r] != node["id"])
    # Roll up descendant page unions. Parents may precede or follow children
    # in OCR order; recursion makes aggregation independent of output order.
    children: dict[str, list[str]] = defaultdict(list)
    for node in nodes:
        if node["parent"]:
            children[node["parent"]].append(node["id"])

    def rollup(identifier: str) -> set[int]:
        node = by_id[identifier]
        pages = set(node["pages"])
        for child in children[identifier]:
            pages.update(rollup(child))
        node["pages"] = sorted(pages)
        node["n_pages"] = len(pages)
        node["see"] = sorted(set(node["see"]))
        return pages

    for node in nodes:
        if not node["parent"]:
            rollup(node["id"])
    return nodes, unresolved


def build_postings(nodes: list[Record], records: list[Record]) -> list[Record]:
    """Union bilingual flags, then inherit child postings into their ancestors."""
    by_record = {r["id"]: r for r in records}
    by_node = {n["id"]: n for n in nodes}
    flags: dict[tuple[str, int, int], set[str]] = defaultdict(set)
    for node in nodes:
        for language in ("fr", "en"):
            record = by_record.get(node[f"printed_{language}_id"])
            if not record:
                continue
            for ref in record["refs"]:
                term = node
                while term:
                    flags[(term["id"], ref["pdf"], ref["printed"])].update(ref["flags"])
                    term = by_node.get(term["parent"])
    return [
        {"term_id": term, "pdf": pdf, "printed": printed, "flags": sorted(value)}
        for (term, pdf, printed), value in sorted(flags.items())
    ]
