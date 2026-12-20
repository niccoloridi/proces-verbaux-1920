"""Corpus invariants and adversarial cases for the segment build."""

import json
import re
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pv1920 import cli, paths
from pv1920.cli import app
from pv1920.db import load
from pv1920.db.load import HTMLAudit, decode, freeze_manifest, load_db, validate
from pv1920.ingest.markdown import md_to_html, md_to_text
from pv1920.ingest.segments import build_segments, eligible_pages, full_language, make_segments, text_sha
from pv1920.server.app import create_app


@pytest.fixture(scope="module")
def corpus():
    paths.BUILD.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=paths.BUILD, prefix="segment-tests-") as directory:
        root = Path(directory)
        first = build_segments(output_dir=root / "first")
        second = build_segments(output_dir=root / "second")
        load_db(segment_dir=root / "first", db=root / "pv.sqlite")
        yield root, first, second


def test_complete_rows_and_stable_ids(corpus):
    root, first, second = corpus
    data = json.loads(paths.INTERIM.read_text())
    one = [json.loads(line) for line in (root / "first/segments.jsonl").read_text().splitlines()]
    two = [json.loads(line) for line in (root / "second/segments.jsonl").read_text().splitlines()]
    assert one == two  # Includes text, bounding boxes, ordinals and merged row IDs.
    assert first["merges"] == second["merges"]
    assert first["input_sha256"] == second["input_sha256"]
    expected = Counter(f"s{p['pdf']:04d}.{i:02d}" for p in eligible_pages(data)
                       for i, _ in enumerate(p["rows"], 1))
    represented = Counter(sid for segment in one for sid in [segment["id"], *segment["merged_ids"]])
    assert represented == expected
    assert len(one) + len(first["merges"]) == sum(expected.values())
    assert {s["meeting"] for s in one if s["meeting"]} == set(range(1, 36))
    assert {s["doc"] for s in one} == {"front", "minutes", "annex", "index"}
    for segment in one:
        assert re.fullmatch(r"s\d{4}\.\d{2}", segment["id"])
        audit = HTMLAudit()
        for lang in ("fr", "en", "full"):
            value = segment[f"{lang}_html"]
            assert not re.search(r"\*\*|\$\^|\\\*|(?m:^\s*#)", value)
            audit.feed(value)
            text = segment[f"{lang}_text"]
            assert not re.search(r"\*\*|\$\^|\\\*|#|\x01|\x02", text)
        assert not audit.errors
        assert Counter(audit.references) == Counter(segment["notes"])
    assert validate(db=root / "pv.sqlite", segment_dir=root / "first") == []


def test_notes_annexes_and_metadata(corpus):
    root, first, _ = corpus
    with sqlite3.connect(root / "pv.sqlite") as connection:
        assert connection.execute("SELECT COUNT(*) FROM meeting").fetchone()[0] == 35
        assert connection.execute("SELECT COUNT(*) FROM note").fetchone()[0] == 21
        public = connection.execute("SELECT n FROM meeting WHERE public=1 ORDER BY n").fetchall()
        assert public == [(1,), (35,)]
        annexes = connection.execute("SELECT id,seg_id FROM annex").fetchall()
        assert len(annexes) == 76
        assert connection.execute("SELECT pdf,seg_id FROM annex WHERE id='m30.a1'").fetchone() == (
            633, "s0633.01")
        assert connection.execute("SELECT seg_id FROM annex WHERE id='m12.a3bis'").fetchone()
        assert len({sid for aid, sid in annexes if aid in {"m24.a4", "m24.a5"}}) == 2
        for aid, sid in annexes:
            assert connection.execute("SELECT annex_id FROM segment WHERE id=?", (sid,)).fetchone() == (aid,)
        metadata = dict(connection.execute("SELECT key,value FROM meta"))
        assert int(metadata["n_segments"]) == first["counts"]["segments"]
        assert metadata["build_utc"] and metadata["version"]
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()


def _page(pdf, text, row_type="pair", meeting=1, layout="bilingual", markers=None, notes=None):
    block = {"kind": "text", "md": text, "bbox": [.1, .2, .4, .8], "markers": markers or []}
    row = {"type": row_type, "fr" if row_type == "pair" else "full": [block]}
    return {"pdf": pdf, "printed": pdf - 10, "meeting": meeting, "layout": layout,
            "rows": [] if layout == "blank" else [row], "notes": notes or []}


def test_cross_page_chains_and_blanks():
    pages = [_page(11, "Une phrase"), _page(12, "ignored", layout="blank"),
             _page(13, "continue encore"), _page(14, "et finit.")]
    segments, merges = make_segments({"pages": pages})
    assert len(segments) == 1 and len(merges) == 2
    segment = segments[0]
    assert segment["id"] == "s0011.01" and segment["pdf_to"] == 14
    assert segment["merged_ids"] == ["s0013.01", "s0014.01"]
    assert [item["pdf"] for item in segment["bbox_fr"]] == [11, 13, 14]
    assert segment["fr_text"] == "Une phrase continue encore et finit."
    assert [p["pdf"] for p in segment["page_markers"]] == [11, 13, 14]


@pytest.mark.parametrize("terminal", list('.:;!?»”")'))
def test_terminal_punctuation_prevents_merge(terminal):
    segments, merges = make_segments({"pages": [_page(11, "Texte" + terminal), _page(12, "suite")]})
    assert len(segments) == 2 and not merges


def test_boundaries_full_rows_and_bbox_union():
    assert not make_segments({"pages": [_page(11, "Texte"), _page(12, "Majuscule")]})[1]
    assert not make_segments({"pages": [_page(11, "Texte"), _page(12, "suite", meeting=2)]})[1]
    full, merges = make_segments({"pages": [_page(11, "Texte", "full"), _page(12, "suite.", "full")]})
    assert len(full) == 1 and merges and full[0]["full_text"] == "Texte suite."
    page = _page(11, "Texte.")
    page["rows"][0]["fr"].append({"kind": "list", "md": "Encore", "bbox": [.2, .1, .8, .6]})
    segment = make_segments({"pages": [page]})[0][0]
    assert segment["bbox_fr"] == [.1, .1, .8, .8] and segment["kind"] == "mixed"


def test_markdown_sanitization_tables_and_note_offsets():
    md = '# **Bonjour** *monde* _ici_ $^{1)}$ <script>alert("x")</script> \\*'
    marker = {"offset": md.index("1)"), "note_id": "p0011.fr.n1"}
    rendered = md_to_html(md, [marker], {"p0011.fr.n1": {"n": "1"}})
    assert '<a class="nref" href="#p0011.fr.n1" id="ref-p0011.fr.n1">1</a>' in rendered
    assert "<script>" not in rendered and "&lt;script&gt;" in rendered
    assert "<strong>Bonjour</strong>" in rendered and "<em>monde</em>" in rendered
    audit = HTMLAudit()
    audit.feed(rendered)
    assert not audit.errors
    table = md_to_html("Before\n| A | B |\n| --- | :---: |\n| a | b |\nAfter")
    assert table.count("<table>") == 1 and table.count("<th>") == 2 and table.count("<td>") == 2
    assert "Before" in table and "After" in table and "---" not in table
    assert md_to_text("# **Bonjour** $^{1)}$ \\* [tbl-0.md](tbl-0.md)") == "Bonjour"


def test_orphan_note_fallback():
    note = {"id": "p0011.fr.n1", "col": "fr", "n": "1", "md": "Note"}
    segment = make_segments({"pages": [_page(11, "Texte.", notes=[note])]})[0][0]
    assert segment["notes"] == [note["id"]]
    assert f'href="#{note["id"]}"' in segment["fr_html"]


def test_validate_fails_on_corruption(corpus):
    root, _, _ = corpus
    damaged = root / "damaged.sqlite"
    damaged.write_bytes((root / "pv.sqlite").read_bytes())
    with sqlite3.connect(damaged) as connection:
        connection.execute("DELETE FROM note WHERE id=(SELECT id FROM note LIMIT 1)")
    errors = validate(db=damaged, segment_dir=root / "first")
    assert any("21 notes" in error for error in errors)


def test_cli_stages_and_nonzero_validation(corpus, monkeypatch):
    root, _, _ = corpus
    monkeypatch.setattr(paths, "SEGMENTS", root / "first")
    monkeypatch.setattr(paths, "DB", root / "cli.sqlite")
    manifest = root / "cli-manifest.tsv"
    monkeypatch.setattr(load, "MANIFEST", manifest)
    stages = []
    later = [name for name in cli.STAGES if name not in ("segments", "db")]  # every stage after db
    for name in later:
        monkeypatch.setitem(cli.STAGES, name, lambda name=name: stages.append(name))
    runner = CliRunner()
    assert runner.invoke(app, ["build", "--from", "db"]).exit_code == 0
    assert stages == later
    assert not manifest.exists()
    assert runner.invoke(app, ["build", "--from", "db", "--freeze-ids"]).exit_code == 0
    assert manifest.read_text().startswith("id\ttext_sha\n")
    assert runner.invoke(app, ["validate"]).exit_code == 0
    assert runner.invoke(app, ["build", "--from", "unknown"]).exit_code != 0
    monkeypatch.setattr(paths, "DB", root / "absent.sqlite")
    assert runner.invoke(app, ["validate"]).exit_code != 0


def test_annex_ranges(corpus):
    root, _, _ = corpus
    with load.connect(root / "pv.sqlite") as connection:
        for aid, start, end in (("m34.a1", 703, 759), ("m2.a7", 61, 109), ("m2.a6", 54, 60)):
            span = connection.execute("SELECT pdf,pdf_to FROM annex WHERE id=?", (aid,)).fetchone()
            assert tuple(span) == (start, end)
            segments = connection.execute(
                "SELECT doc,annex_id FROM segment WHERE pdf_from BETWEEN ? AND ?", (start, end)).fetchall()
            assert segments and all(tuple(s) == ("annex", aid) for s in segments)


@pytest.mark.parametrize("row_type", ["pair", "full"])
@pytest.mark.parametrize("kind", ["text", "title", "list", "table"])
def test_short_annex_headings_any_kind(row_type, kind):
    first = _page(11, "ANNEXE No IV bis.", row_type)
    first["rows"][0]["fr" if row_type == "pair" else "full"][0]["kind"] = kind
    segments, _ = make_segments({"pages": [first, _page(12, "Contents."),
                                             _page(13, "ANNEX No 5.", row_type),
                                             _page(14, "Meeting.", meeting=2)]})
    assert [s["annex_id"] for s in segments] == ["m1.a4bis", "m1.a4bis", "m1.a5", None]
    prose = _page(11, "See ANNEXE No. 4.")
    assert make_segments({"pages": [prose]})[0][0]["annex_id"] is None


def test_required_continuations_and_full_row_boundaries(corpus):
    root, _, _ = corpus
    with load.connect(root / "pv.sqlite") as connection:
        segments = {s["id"]: decode(s) for s in connection.execute("SELECT * FROM segment")}
    for left, right in (("s0115.05", "s0116.01"), ("s0203.10", "s0204.01"),
                        ("s0299.07", "s0300.01"), ("s0404.16", "s0405.01"), ("s0012.07", "s0013.01")):
        assert right in segments[left]["merged_ids"] and right not in segments
    assert "s0725.01" not in segments["s0724.07"]["merged_ids"]
    assert {"s0607.01", "s0637.01"} <= segments.keys()
    assert "prétendu" in segments["s0017.09"]["fr_text"]
    assert "Root-Phillimore" in segments["s0404.16"]["fr_text"]
    for s in segments.values():
        for lang in ("fr", "en", "full"):
            assert "-</p><p>" not in s[f"{lang}_html"]
            assert not re.search(r"</?t[drh]|<table|\| --- \|", s[f"{lang}_text"])


@pytest.mark.parametrize("layout", ["mono2col", "full"])
def test_no_full_merges_on_monolingual_layouts(layout):
    assert not make_segments({"pages": [_page(11, "Texte", "full", layout=layout),
                                        _page(12, "suite", "full", layout=layout)]})[1]


@pytest.mark.parametrize(("before", "after", "joined"), [
    ("pré-", "tendu", "prétendu"), ("Root-", "Phillimore", "Root-Phillimore"),
    ("la", "Cour", "la Cour"), ("l'", "Etat", "l' Etat"),
])
def test_merge_join_text_html_and_verbatim_md(before, after, joined):
    segments, merges = make_segments({"pages": [_page(11, before), _page(12, after)]})
    assert len(merges) == 1
    assert segments[0]["fr_text"] == joined
    assert segments[0]["fr_html"] == f"<p>{joined}</p>"
    assert segments[0]["fr_md"] == before + "\n" + after
    assert [p["fr_md"] for p in segments[0]["parts"]] == [before, after]


def test_title_excluded_from_capital_continuation():
    right = _page(12, "Cour")
    right["rows"][0]["fr"][0]["kind"] = "title"
    assert not make_segments({"pages": [_page(11, "la"), right]})[1]


def test_aliases_and_api(corpus):
    root, first, _ = corpus
    with load.connect(root / "pv.sqlite") as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        aliases = connection.execute("SELECT * FROM segment_alias").fetchall()
        assert len(aliases) == first["counts"]["merges"]
        for alias in aliases:
            assert alias["reason"] == "merged" and alias["since_version"] == "2"
            segment = decode(connection.execute(
                "SELECT * FROM segment WHERE id=?", (alias["new_id"],)).fetchone())
            assert alias["old_id"] in segment["merged_ids"]
    client = TestClient(create_app(db=root / "pv.sqlite"))
    response = client.get("/api/segments/s0014.01")
    assert response.status_code == 200
    assert response.json()["id"] == "s0013.03" and response.json()["alias_of"] == "s0014.01"
    direct = client.get("/api/segments/s0013.03").json()
    assert "alias_of" not in direct
    assert direct == {k: v for k, v in response.json().items() if k != "alias_of"}


def test_manifest_validation(corpus):
    root, _, _ = corpus
    manifest = root / "manifest.tsv"
    freeze_manifest(root / "pv.sqlite", manifest)
    baseline = manifest.read_bytes()
    assert validate(db=root / "pv.sqlite", segment_dir=root / "first", manifest=manifest) == []
    freeze_manifest(root / "pv.sqlite", manifest)
    assert manifest.read_bytes() == baseline
    manifest.write_text("id\ttext_sha\ns0014.01\told-hash\n")
    assert validate(db=root / "pv.sqlite", segment_dir=root / "first", manifest=manifest) == []
    freeze_manifest(root / "pv.sqlite", manifest)
    assert "s0014.01\told-hash\n" in manifest.read_text()
    manifest.write_text("id\ttext_sha\ns9999.01\told-hash\n")
    assert any("without an alias" in e for e in validate(
        db=root / "pv.sqlite", segment_dir=root / "first", manifest=manifest))
    with pytest.raises(ValueError, match="without an alias"):
        freeze_manifest(root / "pv.sqlite", manifest)
    assert "s9999.01" in manifest.read_text()
    manifest.write_text("id\ttext_sha\ns0013.03\told-hash\n")
    with pytest.warns(UserWarning, match="text_sha changed"):
        assert validate(db=root / "pv.sqlite", segment_dir=root / "first", manifest=manifest) == []


def test_schema_metadata_and_foreign_keys(corpus):
    root, _, _ = corpus
    data = json.loads(paths.INTERIM.read_text())
    pages = {p["pdf"]: p for p in data["pages"]}
    texts = yaml.safe_load((paths.CURATED / "texts.yaml").read_text())["texts"]
    with load.connect(root / "pv.sqlite") as connection:
        counts = Counter()
        for row in connection.execute("SELECT * FROM segment ORDER BY ord"):
            s = decode(row)
            counts[s["section"]] += 1
            assert s["ord_in_meeting"] == counts[s["section"]]
            assert s["section"] == (s["doc"] if s["doc"] in {"front", "index"} else f"m{s['meeting']:02d}")
            assert s["lang"] == ("both" if s["row_type"] == "pair" else full_language(s["full_text"]))
            assert s["align_flag"] == ("one_sided" if s["row_type"] == "pair"
                                        and bool(s["fr_text"]) != bool(s["en_text"]) else None)
            assert s["text_sha"] == text_sha(s)
            expected = next((t["id"] for t in texts if t["src"] == "pv"
                             and t["pdf"][0] <= s["pdf_from"] <= t["pdf"][1]), None)
            assert s["text_id"] == expected and s["text_id"] != "S5"
            ids = [s["id"], *s["merged_ids"]]
            assert len(s["parts"]) == len(ids)
            for part, sid in zip(s["parts"], ids, strict=True):
                pdf, row_ord = map(int, sid[1:].split("."))
                row = pages[pdf]["rows"][row_ord - 1]
                assert part == {"pdf": pdf, **{f"{lang}_md": "\n".join(b["md"] for b in row.get(lang, []))
                                              for lang in ("fr", "en", "full")}}
        assert set(counts) == {"front", "index", *(f"m{n:02d}" for n in range(1, 36))}
        for page in connection.execute("SELECT pdf,folio FROM page"):
            assert page["folio"] == pages[page["pdf"]].get("folio")
        indexes = {r[1] for r in connection.execute("PRAGMA index_list(segment)")}
        assert {"segment_section_ord", "segment_annex", "segment_text"} <= indexes
    with sqlite3.connect(root / "pv.sqlite") as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError), connection:
            connection.execute("UPDATE segment SET annex_id='missing' WHERE id='s0013.03'")


@pytest.mark.parametrize(("text", "lang"), [
    ("La Cour est dans le pays et les juges sont de la région.", "fr"),
    ("The Court is in the country and the judges are of the region.", "en"),
    ("Article 6.", "und"),
])
def test_full_language_stopwords(text, lang):
    assert full_language(text) == lang


def test_row_id_limit():
    page = _page(11, "Texte.")
    page["rows"] *= 99
    assert make_segments({"pages": [page]})[0][-1]["id"] == "s0011.99"
    page["rows"].append(page["rows"][0])
    with pytest.raises(ValueError, match="row exceeds"):
        make_segments({"pages": [page]})


@pytest.mark.parametrize("md", [
    "| A | B |\n| --- | :---: |\n| a | b |",
    "<table><tr><th>A</th><th>B</th></tr><tr><td>a</td><td>b</td></tr></table>",
])
def test_table_cell_text(md):
    assert md_to_text(md) == "A · B · a · b"
