"""Printed index: grammar, corpus regression and referential-integrity checks (offline)."""

import json
from collections import Counter, defaultdict

import pytest

from pv1920.index.build import OUTPUT, build
from pv1920.index.printed import Audit, clean_label, extract_see, parse_index, parse_refs, range_end
from pv1920.index.tree import align_entries, build_postings, build_tree, parent_id, resolve_target, slug
from pv1920.paths import INTERIM, PDF_PRINTED_OFFSET


@pytest.fixture(scope="module")
def corpus():
    pages = json.loads(INTERIM.read_text())["pages"]
    fr, fa = parse_index(pages, "fr")
    en, ea = parse_index(pages, "en")
    pairs, _ = align_entries(fr, en)
    nodes, unresolved = build_tree(fr, en, pairs)
    return fr, en, pairs, nodes, unresolved, fa, ea


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("224/32", list(range(224, 233))),
        ("615/6", [615, 616]),
        ("107/9", [107, 108, 109]),
        ("1198/200", [1198, 1199, 1200]),
        ("699/700", [699, 700]),
    ],
)
def test_abbreviated_ranges(token, expected):
    refs = parse_refs(token)
    assert [r["printed"] for r in refs] == expected
    assert all(r["pdf"] == r["printed"] + PDF_PRINTED_OFFSET for r in refs)


def test_flags_and_parenthetical_article_qualifiers():
    refs = parse_refs("165 (texte), 332/3 et seq., 653 (28bis), 655 (22bis), 549 (text)")
    assert refs[0]["flags"] == ["texte"]
    assert refs[1]["seq"] and refs[2]["seq"]
    assert refs[1]["flags"] == ["seq"]
    assert refs[3]["art_qual"] == "28bis"
    assert refs[4]["art_qual"] == "22bis"
    assert refs[5]["flags"] == ["texte"]
    assert [r["printed"] for r in parse_refs("489 seq. (cf. 480 seq.)")] == [489, 480]
    assert [r["printed"] for r in parse_refs("489 seq. (see 480 seq.)")] == [489, 480]
    note = parse_refs("— 1 — note")[0]
    assert note["printed"] == 1 and note["flags"] == ["note"]
    assert "note" in note["raw"]


@pytest.mark.parametrize(
    ("text", "target"),
    [
        ("(voir Questions)", "Questions"),
        ("voir aussi Juges nationaux", "Juges nationaux"),
        ("(see Jurisdiction)", "Jurisdiction"),
        ("cf. Avant-projet", "Avant-projet"),
    ],
)
def test_cross_reference_grammar(text, target):
    tail, targets = extract_see(text)
    assert targets == [target]
    assert not parse_refs(tail)


def test_residue_and_invalid_ranges_are_audited():
    audit = Audit()
    parse_refs("615/6, mystery 9999", context="Example entry", source_pdf=775, audit=audit)
    assert audit.tokens == 2 and audit.parsed == 1
    assert {item["token"] for item in audit.unparsed} == {"9999", "mystery"}
    assert all(item["context"] == "Example entry" and item["source_pdf"] == 775 for item in audit.unparsed)
    with pytest.raises(ValueError):
        range_end(232, "224")


def test_markdown_and_slug():
    assert clean_label(r"**Compétence** \*obligatoire* $^{12}$") == "Compétence obligatoire"
    assert slug("Compétence de la Cour") == "competence-de-la-cour"
    assert slug("Vœux") == "voeux"


def test_exact_compulsory_jurisdiction_pages_and_alignment(corpus):
    fr, en, pairs, *_ = corpus
    compulsory = next(r for r in fr if r["heading"] == "Compétence de la Cour" and r["sub"] == "obligatoire")
    expected = {45, 104, *range(224, 233), 233, 244, 286, *range(308, 312), 314, 582, 583, 615, 616, 619, 651}
    assert {r["printed"] for r in compulsory["refs"]} == expected
    match = next(p for p in pairs if p["fr_id"] == compulsory["id"])
    english = next(r for r in en if r["id"] == match["en_id"])
    assert (english["heading"], english["sub"]) == ("Jurisdiction of the Court", "compulsory")
    assert match["jaccard"] == 1


def test_nested_article_lists_and_reading_order_repairs(corpus):
    fr, en, *_ = corpus
    for records in (fr, en):
        draft = [r for r in records if r["heading"].startswith(("Avant-projet", "Draft scheme"))]
        articles = [r for r in draft if r["article_ref"]]
        assert Counter(r["article_ref"]["part"] for r in articles) == {"organisation": 22, "procedure": 11}
        organisation = next(
            r for r in articles if r["article_ref"] == {"part": "organisation", "art": "28", "range": None}
        )
        assert any(q["printed"] == 653 and q["art_qual"] == "28bis" for q in organisation["refs"])
        procedure = next(
            r for r in articles if r["article_ref"] == {"part": "procedure", "art": "12", "range": [12, 15]}
        )
        assert [q["printed"] for q in procedure["refs"]] == [590, 641, 656]
        assert procedure["refs"][-1]["art_qual"] == "15"
        votes = [r for r in records if r["heading"].startswith("Root—Phillimore") and r["article_ref"]]
        assert len(votes) == 28
        article_21 = next(r for r in votes if r["article_ref"]["range"] == [21, 22])
        assert {q["printed"] for q in article_21["refs"]} == {480, 489}
    representation = next(
        r for r in fr if r["heading"] == "Représentation" and r["sub"] == "des systèmes juridiques"
    )
    assert {q["printed"] for q in representation["refs"]} >= {111, 126, 129, 754}
    assert not any(r["heading"].startswith(("129", "partielles)", "M. Members")) for r in fr + en)


def test_reference_resolution_prefers_heading_context(corpus):
    fr, en, *_ = corpus
    lookup = {r["id"]: r for r in fr + en}
    election = resolve_target("Election", fr)
    assert [lookup[i]["heading"] for i in election] == ["Election des juges"]
    assert all(lookup[i]["sub"] is None for i in resolve_target("Résidence", fr))
    assert {lookup[i]["heading"] for i in resolve_target("Conventions", fr)} == {
        "Convention de la Haye (1899)",
        "Convention de la Haye (1907)",
    }
    assert not resolve_target("traitements", fr)
    assert [lookup[i]["heading"] for i in resolve_target("Salary", en)] == ["Salaries of judges"]


def test_tree_integrity_and_postings_agree(corpus):
    fr, en, _, nodes, _, *_ = corpus
    by_id = {n["id"]: n for n in nodes}
    assert len(by_id) == len(nodes)
    assert {n["printed_fr_id"] for n in nodes} - {None} == {r["id"] for r in fr}
    assert {n["printed_en_id"] for n in nodes} - {None} == {r["id"] for r in en}
    for node in nodes:
        assert node["pages"] == sorted(set(node["pages"]))
        assert node["n_pages"] == len(node["pages"])
        assert set(node["see"]) <= by_id.keys()
        ancestors = {node["id"]}
        parent = node["parent"]
        while parent:
            assert parent in by_id and parent not in ancestors
            ancestors.add(parent)
            parent = by_id[parent]["parent"]
    postings = build_postings(nodes, fr + en)
    pages = defaultdict(set)
    flags = {}
    for posting in postings:
        key = (posting["term_id"], posting["pdf"])
        assert key not in flags
        flags[key] = set(posting["flags"])
        assert posting["pdf"] == posting["printed"] + PDF_PRINTED_OFFSET
        pages[posting["term_id"]].add(posting["pdf"])
    for node in nodes:
        assert pages[node["id"]] == set(node["pages"])
    for record in fr + en:
        node = next(n for n in nodes if record["id"] in (n["printed_fr_id"], n["printed_en_id"]))
        for ref in record["refs"]:
            assert ref["pdf"] == ref["printed"] + PDF_PRINTED_OFFSET
            assert set(ref["flags"]) <= flags[node["id"], ref["pdf"]]


def test_corpus_quality_and_alignment_evidence(corpus):
    fr, en, pairs, _, unresolved, fa, ea = corpus
    for audit in (fa, ea):
        assert audit.parsed / audit.tokens >= 0.99
        assert not audit.unparsed
    assert len({p["fr_id"] for p in pairs}) / len(fr) >= 0.95
    assert all(p["jaccard"] >= 0.6 for p in pairs)
    assert len({p["fr_id"] for p in pairs}) == len(pairs)
    assert {u["target"] for u in unresolved} == {"traitements", "Préface, p. III", "preface p. III"}
    for records in (fr, en):
        ids = {r["id"] for r in records}
        assert len(ids) == len(records)
        assert all(parent_id(r) is None or parent_id(r) in ids for r in records)
        assert all(r["raw"] and r["heading"] for r in records)


def test_build_is_reproducible_and_report_matches_artifacts():
    report = build()
    files = [
        OUTPUT / name
        for name in (
            "printed_fr.jsonl",
            "printed_en.jsonl",
            "align.jsonl",
            "tree.json",
            "postings_printed.jsonl",
            "report.json",
        )
    ]
    before = [path.read_bytes() for path in files]
    assert build() == report
    assert [path.read_bytes() for path in files] == before
    for lang in ("fr", "en"):
        rows = [json.loads(line) for line in (OUTPUT / f"printed_{lang}.jsonl").read_text().splitlines()]
        assert len(rows) == report[lang]["records"]
    assert report["boundaries"]["fr"]["pdf"] == [775, 780]
    assert report["boundaries"]["en"]["pdf"] == [781, 786]
    assert [p["pdf"] for p in report["boundaries"]["after_index"]] == list(range(787, 797))
    assert len(report["top_20_headings"]) == 20
