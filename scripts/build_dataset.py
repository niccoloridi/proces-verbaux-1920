# ruff: noqa: E501  (long lines are prose in the README and description templates)
"""Build the Zenodo dataset package for the 1920 Procès-verbaux edition.

  uv run python scripts/build_dataset.py [--version 0.9.0]

Writes exports/zenodo/pv1920-dataset-<version>/ (CSV/JSONL/Turtle, README, licence, citation, Zenodo
metadata) and a zip of it. Reads data/build (database, thesaurus postings, printed index) and the
concept-tag audit logs; never writes to them. The unpublished propositions layer, embeddings and caches
are not included.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import re
import shutil
import sqlite3
import zipfile
from pathlib import Path

from pv1920 import paths

ROOT = paths.ROOT
BASE = "https://niccoloridi.com/proces-verbaux/"
IA = "https://archive.org/details/procsverbauxof00leaguoft"
ORCID = "0000-0002-7118-9555"
TITLE = "Procès-verbaux du Comité consultatif de juristes, 1920 – digital edition"
SUBTITLE = "Bilingual text, structure and analytical index of the minutes that drafted the PCIJ Statute"
CREATED = ("2026-11-11", "2026-11-24")
LOG = ROOT / "data/build/annotate/concept_tags_luna"


def rows(db, sql):
    cur = db.execute(sql)
    cols = [c[0] for c in cur.description]
    return cols, [list(r) for r in cur.fetchall()]


def write_csv(path: Path, cols, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(data)
    return len(data)


def write_jsonl(path: Path, items):
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as f:
        for item in items:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
            n += 1
    return n


def load(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def route(meeting, section):
    return str(meeting) if meeting else section


def ttl_str(text: str, lang: str | None = None) -> str:
    esc = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{esc}"' + (f"@{lang}" if lang else "")


def build(version: str, doi: str = "") -> Path:
    out = ROOT / f"exports/zenodo/pv1920-dataset-{version}"
    if out.exists():
        shutil.rmtree(out)
    d = out / "data"
    db = sqlite3.connect(paths.DB)
    counts: dict[str, int] = {}

    # ---- text and structure
    cols, data = rows(
        db, "select n, date, public, pdf_start, pdf_end, title_fr, title_en from meeting order by n"
    )
    counts["meetings.csv"] = write_csv(d / "meetings.csv", cols, data)
    cols, data = rows(db, "select pdf, printed, folio, layout, meeting from page order by pdf")
    counts["pages.csv"] = write_csv(d / "pages.csv", cols, data)
    seg_cols = (
        "id, meeting, section, doc, annex_id, pdf_from, pdf_to, printed_from, layout, kind, row_type, lang, "
        "ord, ord_in_meeting, text_id, align_flag, fr_text, en_text, full_text, merged_ids, bbox_fr, bbox_en, "
        "bbox_full"
    )
    cols, data = rows(db, f"select {seg_cols} from segment order by ord")
    i_m, i_s, i_id = cols.index("meeting"), cols.index("section"), cols.index("id")
    data = [[*r, f"{BASE}#/m/{route(r[i_m], r[i_s])}/{r[i_id]}"] for r in data]
    counts["segments.csv"] = write_csv(d / "segments.csv", [*cols, "permalink"], data)
    counts["segments.jsonl"] = write_jsonl(
        d / "segments.jsonl", (dict(zip([*cols, "permalink"], r, strict=True)) for r in data)
    )
    shutil.copyfile(ROOT / "data/curated/segment_manifest.tsv", d / "segment_manifest.tsv")
    counts["segment_manifest.tsv"] = sum(1 for _ in (d / "segment_manifest.tsv").open()) - 1
    cols, data = rows(db, "select old_id, new_id, reason, since_version from segment_alias order by old_id")
    counts["segment_aliases.csv"] = write_csv(d / "segment_aliases.csv", cols, data)
    cols, data = rows(db, "select id, page_pdf, seg_id, col, n, text from note order by page_pdf, col, n")
    counts["footnotes.csv"] = write_csv(d / "footnotes.csv", cols, data)
    cols, data = rows(
        db,
        "select id, meeting, number, pdf, pdf_to, label_fr, label_en, seg_id from annex order by meeting, "
        "cast(number as integer)",
    )
    counts["annexes.csv"] = write_csv(d / "annexes.csv", cols, data)

    # ---- people, turns, documents
    cols, data = rows(
        db,
        "select id, name, state, seat, role, orig_lang, forms_fr, forms_en, present_from, present_to, "
        "note from person order by id",
    )
    counts["persons.csv"] = write_csv(d / "persons.csv", cols, data)
    cols, data = rows(db, "select meeting, person_id, kind, note from presence order by meeting, person_id")
    counts["presence.csv"] = write_csv(d / "presence.csv", cols, data)
    cols, data = rows(
        db,
        "select t.id, t.meeting, t.n, t.speaker_id, t.capacity, t.conf as attribution, t.orig_lang, "
        "t.words_fr, t.words_en, (select group_concat(seg_id, ';') from (select seg_id from turn_segment "
        "where turn_id = t.id order by ord)) as seg_ids from turn t order by t.meeting, t.n",
    )
    counts["turns.csv"] = write_csv(d / "turns.csv", cols, data)
    cols, data = rows(
        db,
        "select d.id, d.kind, d.meeting, d.date, d.annex_id, d.turn_id, d.title_fr, d.title_en, "
        "d.delivered_by, (select group_concat(author_id, ';') from (select author_id from document_author "
        "where document_id = d.id order by ord)) as authors, d.printed_from, d.printed_to, d.pdf_from, "
        "d.pdf_to, d.lang, d.stage, d.text_id, d.seg_id from document d order by d.meeting, d.pdf_from",
    )
    counts["documents.csv"] = write_csv(d / "documents.csv", cols, data)

    # ---- provisions
    cols, data = rows(db, "select id, stage, ord, data from provision_text order by ord")
    counts["provisions/texts.csv"] = write_csv(d / "provisions/texts.csv", cols, data)
    cols, data = rows(
        db, "select id, text_id, stage, chapter, num, ord, fr, en from provision_version order by stage, ord"
    )
    counts["provisions/versions.csv"] = write_csv(d / "provisions/versions.csv", cols, data)
    cols, data = rows(
        db, "select id, version_id, n, fr, en, seg_id from provision_para order by version_id, n"
    )
    counts["provisions/paragraphs.csv"] = write_csv(d / "provisions/paragraphs.csv", cols, data)
    cols, data = rows(db, "select id, label_fr, label_en, statute_art, status from lineage order by id")
    counts["provisions/lineages.csv"] = write_csv(d / "provisions/lineages.csv", cols, data)
    cols, data = rows(
        db, "select lineage_id, version_id, stage from lineage_member order by lineage_id, stage"
    )
    counts["provisions/lineage_members.csv"] = write_csv(d / "provisions/lineage_members.csv", cols, data)
    cols, data = rows(
        db,
        "select from_ver, to_ver, relation, score, cos as cosine, tok as token_similarity, "
        '"order" as order_prior, cue_id, status from lineage_edge order by from_ver, to_ver',
    )
    counts["provisions/lineage_edges.csv"] = write_csv(d / "provisions/lineage_edges.csv", cols, data)
    cols, data = rows(db, 'select id, kind, seg_id, lang, start, "end", quote from provision_cue order by id')
    counts["provisions/renumbering_cues.csv"] = write_csv(d / "provisions/renumbering_cues.csv", cols, data)

    # ---- analytical index (thesaurus)
    concepts = [
        dict(zip(("id", "type", "pref_fr", "pref_en", "alt_fr", "alt_en", "scope_note_en"), r, strict=True))
        for r in db.execute(
            "select id, type, pref_fr, pref_en, alt_fr, alt_en, scope_note_en from concept order by id"
        )
    ]
    for c in concepts:
        c["alt_fr"], c["alt_en"] = json.loads(c["alt_fr"] or "[]"), json.loads(c["alt_en"] or "[]")
    broader = db.execute("select child, parent from concept_broader order by child, parent").fetchall()
    related = db.execute("select child, related from concept_related order by child, related").fetchall()
    printed = db.execute("select concept, node_id from concept_printed order by concept, node_id").fetchall()
    counts["thesaurus/concepts.csv"] = write_csv(
        d / "thesaurus/concepts.csv",
        ["id", "type", "pref_fr", "pref_en", "alt_fr", "alt_en", "scope_note_en"],
        [
            [
                c["id"],
                c["type"],
                c["pref_fr"],
                c["pref_en"],
                "; ".join(c["alt_fr"]),
                "; ".join(c["alt_en"]),
                c["scope_note_en"],
            ]
            for c in concepts
        ],
    )
    counts["thesaurus/broader.csv"] = write_csv(d / "thesaurus/broader.csv", ["concept", "broader"], broader)
    counts["thesaurus/related.csv"] = write_csv(d / "thesaurus/related.csv", ["concept", "related"], related)
    counts["thesaurus/printed_index_links.csv"] = write_csv(
        d / "thesaurus/printed_index_links.csv", ["concept", "printed_node"], printed
    )
    parents: dict[str, list[str]] = {}
    for child, parent in broader:
        parents.setdefault(child, []).append(parent)
    rel: dict[str, list[str]] = {}
    for a, b in related:
        rel.setdefault(a, []).append(b)
    uri = lambda cid: f"<{BASE}#/topic/{cid}>"  # noqa: E731
    lines = [
        "@prefix skos: <http://www.w3.org/2004/02/skos/core#> .",
        "@prefix dct: <http://purl.org/dc/terms/> .",
        "",
        f"<{BASE}#/topic> a skos:ConceptScheme ;",
        f"  dct:title {ttl_str('Analytical index of the Procès-verbaux (1920)', 'en')} ,"
        f" {ttl_str('Index analytique des Procès-verbaux (1920)', 'fr')} ;",
        "  dct:license <https://creativecommons.org/licenses/by/4.0/> .",
        "",
    ]
    for c in concepts:
        p = [
            f"{uri(c['id'])} a skos:Concept",
            f"  skos:inScheme <{BASE}#/topic>",
            f"  skos:notation {ttl_str(c['id'])}",
        ]
        for lang in ("fr", "en"):
            if c[f"pref_{lang}"]:
                p.append(f"  skos:prefLabel {ttl_str(c[f'pref_{lang}'], lang)}")
            p += [f"  skos:altLabel {ttl_str(a, lang)}" for a in c[f"alt_{lang}"]]
        if c["scope_note_en"]:
            p.append(f"  skos:scopeNote {ttl_str(c['scope_note_en'], 'en')}")
        p += [f"  skos:broader {uri(x)}" for x in parents.get(c["id"], [])]
        if not parents.get(c["id"]):
            p.append(f"  skos:topConceptOf <{BASE}#/topic>")
        p += [f"  skos:related {uri(x)}" for x in rel.get(c["id"], [])]
        lines.append(" ;\n".join(p) + " .\n")
    (d / "thesaurus/thesaurus.ttl").write_text("\n".join(lines), encoding="utf-8")
    counts["thesaurus/thesaurus.ttl"] = len(concepts)
    src = {"rule": "rule", "llm": "model", "printed": "printed_index"}
    post = []
    for p in load(ROOT / "data/build/thesaurus/postings.jsonl"):
        ev = p.get("evidence") or {}
        post.append(
            [
                p["concept"],
                p["seg_id"],
                src.get(p["source"], p["source"]),
                ev.get("lang", ""),
                ev.get("start", ""),
                ev.get("end", ""),
                ev.get("quote", ""),
            ]
        )
    post.sort(key=lambda r: (r[0], r[1], r[2]))
    counts["thesaurus/postings.csv"] = write_csv(
        d / "thesaurus/postings.csv", ["concept", "seg_id", "source", "lang", "start", "end", "quote"], post
    )
    for lang in ("fr", "en"):
        counts[f"printed_index/printed_index_{lang}.jsonl"] = write_jsonl(
            d / f"printed_index/printed_index_{lang}.jsonl",
            load(ROOT / f"data/build/index/printed_{lang}.jsonl"),
        )

    # ---- audit of rejected model tags (every rejected proposal, its class and final outcome)
    reval = load(LOG / "revalidated.jsonl")
    retried = {(r["seg_id"], r["concept"], r["previous"]): r for r in load(LOG / "retried.jsonl")}
    by_model = {
        (x["revalidation"]["model_seg_id"], x["revalidation"]["model_quote"], x["concept"]): x for x in reval
    }
    known = {c["id"] for c in concepts}
    audit = []
    for r in load(LOG / "rejected.jsonl"):
        row = r["row"]
        key = (row["seg_id"], row["quote"], row["concept"])
        x = by_model.get(key)
        if row["concept"] not in known:
            cls, outcome, final, seg, quote = "unknown_concept", "", "dropped", "", ""
        elif x and x["revalidation"]["class"] != "near":
            cls, outcome, final, seg, quote = (
                x["revalidation"]["class"],
                "",
                "accepted",
                x["seg_id"],
                x["quote"],
            )
        else:
            cls = "near_miss" if x else "no_anchor"
            t = retried.get((row["seg_id"], row["concept"], "near" if x else "discarded"), {})
            outcome = t.get("outcome", "")
            if outcome == "retried_exact":
                final, seg, quote = "accepted", row["seg_id"], t["evidence"]["quote"]
            elif outcome == "unresolved" and x:
                final, seg, quote = "accepted", x["seg_id"], x["quote"]
            else:
                final, seg, quote = "dropped", "", ""
        audit.append(
            [row["seg_id"], row["concept"], row["lang"], row["quote"], cls, outcome, final, seg, quote]
        )
    counts["audit/rejected_model_tags.csv"] = write_csv(
        d / "audit/rejected_model_tags.csv",
        [
            "proposed_seg_id",
            "concept",
            "proposed_lang",
            "proposed_quote",
            "class",
            "retry_outcome",
            "final",
            "final_seg_id",
            "final_quote",
        ],
        audit,
    )

    # ---- documentation and metadata
    final_counts = {k: sum(1 for a in audit if a[6] == k) for k in ("accepted", "dropped")}
    write_docs(out, version, counts, final_counts, db, doi)
    db.close()
    for f in out.rglob("*"):
        if f.is_file() and f.suffix in {".csv", ".jsonl", ".ttl", ".md", ".json", ".cff"}:
            body = f.read_text(encoding="utf-8")
            assert "/Users/" not in body, f"local path in {f}"
            assert not re.search(r"sk-[A-Za-z0-9_-]{20,}", body), f"possible API key in {f}"
    manifest = []
    for f in sorted(out.rglob("*")):
        if f.is_file():
            manifest.append(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.relative_to(out)}")
    (out / "SHA256SUMS.txt").write_text("\n".join(manifest) + "\n", encoding="utf-8")
    zpath = out.parent / f"{out.name}.zip"
    zpath.unlink(missing_ok=True)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(out.rglob("*")):
            if f.is_file():
                z.write(f, f"{out.name}/{f.relative_to(out)}")
    print(json.dumps(counts, indent=1))
    print(
        f"package: {out.relative_to(ROOT)}  zip: {zpath.relative_to(ROOT)} ({zpath.stat().st_size / 1e6:.1f} MB)"
    )
    return out


def write_docs(out: Path, version: str, counts: dict, audit_final: dict, db, doi: str = "") -> None:
    n = lambda q: db.execute(q).fetchone()[0]  # noqa: E731
    post = {s: n(f"select count(*) from posting where source = '{s}'") for s in ("rule", "llm", "printed")}
    today = dt.date.today().isoformat()
    files = "\n".join(f"| `data/{k}` | {v:,} |" for k, v in counts.items())
    readme = f"""# {TITLE}

*{SUBTITLE}.*

Version {version} · released {today} · data created {CREATED[0]} – {CREATED[1]} · Niccolò Ridi (King's College
London, ORCID {ORCID}) · Licence: CC BY 4.0 for the editor's contributions; the 1920 text is treated as in the
public domain (see *Licence and rights*) · Formats: CSV, JSON Lines, RDF Turtle (SKOS), TSV

Structured data behind the digital edition of the *Procès-verbaux of the Proceedings of the Advisory Committee
of Jurists, June 16th – July 24th 1920, with Annexes* (The Hague: Van Langenhuysen Brothers, 1920), the record
of the drafting of the Statute of the Permanent Court of International Justice. Edition: {BASE}

## Status of the text

The French and English texts were transcribed by optical character recognition from the printed volume and
**have not yet been proofread**. They may contain errors of transcription, layout or French–English pairing
(about one per cent of rows). Check the facsimile (each segment's permalink) before quoting.

## Source

Copy held by the University of Toronto (Robarts Library), digitised by the Internet Archive in 2007 at 300 ppi:
{IA} (ARK ark:/13960/t20c4wm3x). Printed page = PDF page − 10. The Statute text (stage S5) is from PCIJ
*Publications*, Series D, No. 1, *Statute and Rules of Court* (Leyden: A. W. Sijthoff, 1926; first edition).

## Contents

| File | Rows |
|---|---|
{files}

- **Segments** are the basic unit: one paired French/English paragraph, or one row of a table or index. The
  identifier `s0345.07` is row 7 of PDF page 345. Identifiers are frozen; merged rows survive in
  `segment_aliases.csv`. `permalink` opens the segment, with its facsimile, in the online edition. `bbox_*` are
  page-normalised boxes [x0, y0, x1, y1] on the scan. Unpaired segments keep their text in `full_text`.
  `segment_manifest.tsv` is the identifier manifest: every frozen identifier with the SHA-256 of its text at the
  freeze, so that later corrections can be traced against it.
- **Turns**: speaking turns with speaker, capacity (member, chair, secretariat, guest, collective) and how the
  speaker was attributed (`cued`, `inferred`, `unresolved`). The minutes are summaries in reported speech.
- **Documents**: the 76 annexes and 46 major interventions, typed and attributed.
- **Provisions**: versions of the draft provisions at six stages (S0 member proposals … S5 Statute), their
  paragraphs, the lineages traced backwards from the Statute by content, and the explicit renumbering cues.
  Lineage edges carry the matching components (cosine similarity of bge-m3 embeddings, token similarity, order
  prior) and a status (`auto` or `review`); they have not yet been signed off editorially.
- **Thesaurus**: the edition's analytical index, a bilingual polyhierarchical thesaurus (CSV and SKOS Turtle;
  concept URIs resolve to the concept page in the edition). `postings.csv` attaches concepts to segments from
  three sources: `rule` ({post["rule"]:,}), `model` ({post["llm"]:,}) and `printed_index` ({post["printed"]:,},
  page-level postings from the 1920 index, without offsets). `lang`/`start`/`end` locate the quotation in the
  segment's text field.
- **Printed index**: the 1920 *Index analytique* as parsed (French and English).
- **Audit**: every model-proposed concept tag that the quotation check first rejected, with its class and final
  outcome ({audit_final["accepted"]:,} accepted, {audit_final["dropped"]:,} dropped).

## Licence and rights

CC BY 4.0 applies to the editor's contributions: the segmentation and identifiers, the structure (turns,
documents, provisions and lineages), the analytical index and its attachments, the audit and the metadata. The
1920 text is treated as in the public domain. The rights position is not certain, and is stated here:

- The volume names the Advisory Committee of Jurists as its author and Van Langenhuysen Brothers of The Hague as
  its printer; the firm no longer exists, and no successor in title is known.
- The League of Nations was dissolved in 1946. The United Nations Office at Geneva states that the United Nations
  holds the copyright in archival materials produced by the League, and licenses its own digitisations for
  non-commercial use only. Whether that claim reaches a volume printed in 1920 is doubtful. This package uses
  the Internet Archive scan, not the United Nations' digitisation.
- Under Dutch law, the law of the place of publication, copyright in a work attributed to an institution lasts
  seventy years from first publication (Auteurswet, art. 38(2)), and so ended in 1990. In the United States,
  works published before 1931 are in the public domain. The Internet Archive lists the scanned copy as not in
  copyright.
- One question remains open: annexes published under a member's name may be protected for that member's lifetime
  and seventy years after; the last of the members, Raul Fernandes, died in 1968.

## How the data were made

OCR with Mistral OCR 4.1 (text) and Apple Vision (word geometry), reconciled into French/English segments;
structure recovered by rules (meetings, annexes, speaker cues, article headings, printed index) and curated. A
language model (OpenAI GPT-6 Luna) proposed concept tags against the closed vocabulary; every tag had to quote
its segment verbatim, checked mechanically. An audit of the rejected tags found that most rejections came from a
defect in the check (unpaired segments), fixed and re-validated; near-misses were retried. Model tags are marked
`model` and remain verified only in that their quotation is in the segment; they have not been hand-checked.

## Citation

Ridi, Niccolò (2026). *{TITLE}* (Version {version}) [Data set]. Zenodo.{f" https://doi.org/{doi}" if doi else ""}
Edition: {BASE}
"""
    (out / "README.md").write_text(readme, encoding="utf-8")
    (out / "LICENSE.txt").write_text(
        "The editor's contributions in this package (segmentation and identifiers, structure, analytical index and\n"
        "attachments, audit, metadata) are licensed under the Creative Commons Attribution 4.0 International\n"
        "licence (CC BY 4.0): https://creativecommons.org/licenses/by/4.0/legalcode\n\n"
        "The 1920 text is treated as in the public domain. The rights position is not certain; see the section\n"
        "'Licence and rights' in README.md.\n",
        encoding="utf-8",
    )
    (out / "CITATION.cff").write_text(
        f"""cff-version: 1.2.0
message: "If you use these data, please cite them as below."
type: dataset
title: "{TITLE}"
version: "{version}"
date-released: "{today}"
license: CC-BY-4.0
url: "{BASE}"{f"{chr(10)}doi: {doi}" if doi else ""}
authors:
  - family-names: Ridi
    given-names: Niccolò
    affiliation: "King's College London"
    orcid: "https://orcid.org/{ORCID}"
""",
        encoding="utf-8",
    )
    desc = (
        "<p>Structured data behind the digital edition of the <em>Procès-verbaux of the Proceedings of the Advisory "
        "Committee of Jurists</em> (The Hague, 16 June – 24 July 1920), which drafted the Statute of the Permanent "
        "Court of International Justice: the French and English text of the 35 meetings and 76 annexes in 6,556 "
        "segments with stable identifiers and facsimile coordinates; speaking turns; documents; draft provisions "
        "traced backwards from the Statute; and a bilingual, polyhierarchical analytical index (466 concepts, also "
        "as SKOS) with passage-level postings, the audit of every rejected model tag, and the identifier manifest.</p>"
        "<p><strong>The transcription has not yet been proofread.</strong></p>"
        "<p>Licence: CC BY 4.0 for the editor's contributions. The 1920 text is treated as in the public domain; "
        "the rights position is not certain and is set out in README.md (United Nations claim to League materials; "
        "member-authored annexes).</p><p>"
        f'Edition: <a href="{BASE}">{BASE}</a>.</p>'
    )
    meta = {
        "metadata": {
            "upload_type": "dataset",
            "title": TITLE,
            "version": version,
            "description": desc,
            "creators": [{"name": "Ridi, Niccolò", "affiliation": "King's College London", "orcid": ORCID}],
            "access_right": "open",
            "license": "cc-by-4.0",
            "keywords": [
                "Permanent Court of International Justice",
                "Advisory Committee of Jurists",
                "travaux préparatoires",
                "international law",
                "history of international law",
                "digital edition",
                "bilingual corpus",
                "thesaurus",
                "SKOS",
            ],
            "related_identifiers": [
                {"identifier": IA, "relation": "isDerivedFrom", "resource_type": "publication-book"},
                {"identifier": BASE, "relation": "isSupplementTo", "resource_type": "other"},
            ],
            "language": "fra",
            "notes": (
                "French and English parallel text; transcription not yet proofread. Licence: CC BY 4.0 for the "
                "editor's contributions; the 1920 text is treated as in the public domain (see README.md)."
            ),
        }
    }
    (out / "zenodo_metadata.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8"
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="0.9.0")
    ap.add_argument("--doi", default="", help="reserved or minted DOI to print in README and CITATION.cff")
    a = ap.parse_args()
    build(a.version, a.doi)
