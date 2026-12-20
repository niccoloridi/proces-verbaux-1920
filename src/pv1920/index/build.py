"""Build printed-index artifacts: ``.venv/bin/python -m pv1920.index.build``."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from pv1920.index.printed import Audit, Record, parse_index
from pv1920.index.tree import align_entries, build_postings, build_tree, parent_id
from pv1920.paths import BUILD, INTERIM, PDF_PRINTED_OFFSET

OUTPUT = BUILD / "index"


def boundaries(pages: list[Record]) -> Record:
    """Record the inspected index limits and the contents of every later page."""
    after = []
    for page in pages:
        pdf = page["pdf"]
        if 787 <= pdf <= 796:
            kind = (
                "bilingual table of contents"
                if pdf <= 789
                else "library card-pocket label"
                if pdf == 795
                else "blank"
            )
            after.append(
                {"pdf": pdf, "printed": pdf - PDF_PRINTED_OFFSET, "layout": page["layout"], "content": kind}
            )
    return {
        "fr": {
            "pdf": [775, 780],
            "printed": [765, 770],
            "first": "Académie de droit international",
            "last": "Webster, Sir Robert",
        },
        "en": {
            "pdf": [781, 786],
            "printed": [771, 776],
            "first": "Academy of International Law",
            "last": "Webster, Sir Robert",
        },
        "after_index": after,
    }


def _json(path: Path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _jsonl(path: Path, rows):
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def _parse_report(rows: list[Record], audit: Audit) -> Record:
    return {
        "records": len(rows),
        "headings": sum(parent_id(r) is None for r in rows),
        "sub_entries": sum(parent_id(r) is not None and not r["article_ref"] for r in rows),
        "articles": sum(r["article_ref"] is not None for r in rows),
        "expanded_refs": sum(len(r["refs"]) for r in rows),
        "reference_tokens": audit.tokens,
        "parsed_reference_tokens": audit.parsed,
        "parse_percent": round(100 * audit.parsed / audit.tokens, 4) if audit.tokens else 100,
        "unparsed": audit.unparsed,
    }


def build(output: Path = OUTPUT) -> Record:
    pages = json.loads(INTERIM.read_text(encoding="utf-8"))["pages"]
    fr, fa = parse_index(pages, "fr")
    en, ea = parse_index(pages, "en")
    pairs, _ = align_entries(fr, en)
    nodes, unresolved = build_tree(fr, en, pairs)
    postings = build_postings(nodes, fr + en)
    matched_fr = {p["fr_id"] for p in pairs}
    matched_en = {p["en_id"] for p in pairs}
    report = {
        "boundaries": boundaries(pages),
        "fr": _parse_report(fr, fa),
        "en": _parse_report(en, ea),
        "alignment": {
            "pairs": len(pairs),
            "matched_fr": len(matched_fr),
            "matched_en": len(matched_en),
            "fr_percent": round(100 * len(matched_fr) / len(fr), 4),
            "en_percent": round(100 * len(matched_en) / len(en), 4),
            "methods": dict(Counter(p["level"] for p in pairs)),
            "unmatched_fr": [r for r in fr if r["id"] not in matched_fr],
            "unmatched_en": [r for r in en if r["id"] not in matched_en],
        },
        "nodes": len(nodes),
        "postings": len(postings),
        "unresolved_see": unresolved,
        "top_20_headings": [
            {k: n[k] for k in ("id", "label_fr", "label_en", "n_pages")}
            for n in sorted(
                (n for n in nodes if n["type"] == "heading"), key=lambda n: (-n["n_pages"], n["id"])
            )[:20]
        ],
        "semantics": {
            "seq": "Only named pages; open-ended seq. is flagged, not extrapolated.",
            "pages": "Tree page unions include both languages and descendants.",
            "postings": "Page-granular bilingual union, propagated to ancestors.",
            "alignment": "Jaccard >= 0.6; heading then sub-entry, with explicit cross-level matches.",
            "aliases": "Aliases use page sets of resolved see targets; their alignment method is explicit.",
            "unparsed": "Failed numeric candidates and reference-tail residues include their source context.",
        },
        "source_repairs": [
            "FR 779: leading 129, 130... continuation reattached to Représentation / systèmes juridiques.",
            "FR 780: Art. 20–30 reattached to Root–Phillimore Vote from PDF 779.",
            "FR 779: Ricci-Busatti amendments reattached across interleaved Projet de 1907 entry.",
            "EN 785: missing ')' after Arts. 1 to 6, and 9 restored for qualifier parsing.",
            "EN 785: missing ')' in Resolution (homage to earlier schemes) restored for label parsing.",
            "FR/EN: embedded prose sublabels split at second plan, competence, House of, "
            "text adopted, meaning, and Ricci-Busatti's two article amendments.",
        ],
        "limitations": [
            "Unresolved cross-references and unmatched entries are listed verbatim below.",
            "Unmatched entries lack a comparable target or a page match at Jaccard >= 0.6.",
            "Roman preface page III is retained as a see target, without guessing its Arabic PDF mapping.",
            "No UI or segment mapping is included in the printed-index build.",
        ],
    }
    output.mkdir(parents=True, exist_ok=True)
    for name, rows in (
        ("printed_fr", fr),
        ("printed_en", en),
        ("align", pairs),
        ("postings_printed", postings),
    ):
        _jsonl(output / f"{name}.jsonl", rows)
    _json(output / "tree.json", nodes)
    _json(output / "report.json", report)
    return report


def summary(report: Record) -> str:
    lines = [
        "Printed analytical index",
        "FR: PDF 775–780 / printed 765–770; EN: PDF 781–786 / printed 771–776.",
        "PDF 787–789: bilingual contents; 790–794 and 796: blank; 795: library card-pocket label.",
    ]
    for lang in ("fr", "en"):
        r = report[lang]
        lines.append(
            f"{lang.upper()}: {r['records']} records ({r['headings']} headings, "
            f"{r['sub_entries']} sub-entries, {r['articles']} articles); "
            f"{r['parsed_reference_tokens']}/{r['reference_tokens']} ref tokens "
            f"({r['parse_percent']:.2f}%), {r['expanded_refs']} expanded refs; "
            f"{len(r['unparsed'])} unparsed tokens/residues."
        )
    a = report["alignment"]
    lines.append(
        f"Aligned FR: {a['matched_fr']}/{report['fr']['records']} ({a['fr_percent']:.2f}%); "
        f"unmatched FR {len(a['unmatched_fr'])}, EN {len(a['unmatched_en'])}."
    )
    lines.append(
        f"Tree: {report['nodes']} nodes; postings: {report['postings']}; "
        f"unresolved see: {len(report['unresolved_see'])}."
    )
    for item in report["unresolved_see"]:
        lines.append(f"  {item['printed_id']}: {item['target']}")
    lines.append("Top 20 headings by PDF pages:")
    lines.extend(f"  {n['label_fr'] or n['label_en']}: {n['n_pages']}" for n in report["top_20_headings"])
    lines.append("Open-ended seq. references are flagged; their unspecified extent is not guessed.")
    lines.append(
        "Full unmatched entries, unparsed contexts, and source repairs: data/build/index/report.json"
    )
    return "\n".join(lines)


def main():
    print(summary(build()))


if __name__ == "__main__":
    main()
