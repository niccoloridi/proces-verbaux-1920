"""Quote anchoring for model-assisted tags (audit of rejected tags, 2026-11-24).

Pure-function tests: no database access.
"""

import json

import pytest

from pv1920.annotate.validate import quote_ok, validate_row
from pv1920.thesaurus import postings

ROSTER = {"persons": [], "meetings": []}
NO_DB = {"seg_id": "", "seg_ids": ""}  # disable reference lookups against the build database


def segment(fr="", en="", full=""):
    return {"meeting": 1, "fr_text": fr, "en_text": en, "full_text": full}


def row(quote, lang):
    return {"seg_id": "s0001.01", "concept": "c.x", "quote": quote, "lang": lang, "salience": "main"}


def test_quote_labelled_fr_on_unpaired_segment_is_checked_against_full_text():
    segs = {"s0001.01": segment(full="La Cour applique les conventions internationales.")}
    out = validate_row(row("les conventions internationales", "fr"), segs, ROSTER,
                       allowed_ids={"s0001.01"}, references=NO_DB)
    assert out["evidence"]["lang"] == "full"
    text = segs["s0001.01"]["full_text"]
    assert text[out["evidence"]["start"]:out["evidence"]["end"]] == "les conventions internationales"


def test_paired_segment_still_requires_the_stated_language():
    segs = {"s0001.01": segment(fr="La Cour applique.", en="The Court shall apply.")}
    with pytest.raises(ValueError):
        validate_row(row("The Court shall apply", "fr"), segs, ROSTER,
                     allowed_ids={"s0001.01"}, references=NO_DB)


def test_invented_quote_is_still_rejected():
    segs = {"s0001.01": segment(full="La Cour applique les conventions internationales.")}
    with pytest.raises(ValueError):
        validate_row(row("la coutume internationale", "fr"), segs, ROSTER,
                     allowed_ids={"s0001.01"}, references=NO_DB)


def test_quote_ok_normalises_typography_and_line_break_hyphens():
    assert quote_ok("l’obliga- tion de recourir", "l'obligation de recourir") == (0, 26)


def test_loader_anchors_like_the_validator_and_keeps_one_tag_per_concept_and_segment(tmp_path):
    concepts = [{"id": "c.x", "type": "concept", "pref_fr": "", "pref_en": "", "pages": []}]
    text = "Il s’agit de l’arbitrage obligatoire."
    segs = {"s0001.01": {"doc": "minutes", "texts": {"fr": "", "en": "", "full": text}}}
    first = tmp_path / "all.p1.jsonl"
    # straight apostrophe in the quote, typographic one in the source
    first.write_text(json.dumps(row("l'arbitrage obligatoire", "fr")) + "\n")
    second = tmp_path / "revalidated.p1.jsonl"
    # the same (concept, segment) again, as a re-validated row
    second.write_text(json.dumps(row("arbitrage obligatoire", "full")) + "\n")
    out, warnings = postings.build(concepts, segs, {}, [first, second])
    llm = [p for p in out if p["source"] == "llm"]
    assert warnings == [] and len(llm) == 1
    ev = llm[0]["evidence"]
    assert ev["lang"] == "full" and ev["file"] == "all.p1.jsonl"
    assert ev["quote"] == "l’arbitrage obligatoire"  # the source's own span, not the model's typography
