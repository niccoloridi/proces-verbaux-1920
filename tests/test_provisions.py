"""Provisions: corpus acceptance, source limitations, and adversarial parser/API checks."""

import hashlib
import json
import re
import sqlite3
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pv1920 import paths
from pv1920.provisions import stage
from pv1920.provisions.cues import harvest
from pv1920.provisions.units import extract_text, heading
from pv1920.server.routes_provisions import router


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture(scope="module")
def corpus():
    # All test products stay in the provisions build directory, including the test database.
    stage.OUTPUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=stage.OUTPUT, prefix="test-") as directory:
        directory = Path(directory)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(paths, "DB", directory / "pv.sqlite")
            patch.setattr(stage, "OUTPUT", directory / "products")
            with sqlite3.connect(paths.DB) as connection:
                connection.executescript("CREATE TABLE segment(id TEXT PRIMARY KEY); "
                                         "CREATE TABLE other_package(value TEXT); "
                                         "INSERT INTO other_package VALUES ('preserve');")
            first = stage.run()
            before = {p.name: p.read_bytes() for p in stage.OUTPUT.glob("*.jsonl")}
            second = stage.run()
            assert first == second
            assert before == {p.name: p.read_bytes() for p in stage.OUTPUT.glob("*.jsonl")}
            yield {"root": directory, "summary": second, "db": paths.DB,
                   **{name: read_jsonl(stage.OUTPUT / f"{name}.jsonl")
                      for name in ("texts", "versions", "cues", "m31_ledger", "warnings")}}


def test_counts_and_restart(corpus):
    counts = Counter(v["text_id"] for v in corpus["versions"])
    assert counts["S3"] == counts["S4"] == 62
    assert counts["S5"] == 64
    assert counts["S1"] == 57
    assert counts["R"] == 0
    for text in corpus["texts"]:
        assert counts[text["id"]] == text["n_versions"] == corpus["summary"]["per_text"][text["id"]]
    units = {v["id"]: v for v in corpus["versions"]}
    assert {"S1.c0.a1", "S1.c3.a1", "S1.c3.a2bis"} <= units.keys()
    assert "procédure" in units["S1.c3.a1"]["chapter_title_fr"].lower()
    assert [v["num"] for v in corpus["versions"] if v["text_id"] == "S0.m24.a3"] == [
        "29", "30", "31", "32"]


@pytest.mark.parametrize(("text_id", "num", "phrase"), [
    ("S0.m13.a3", "u1", "conscience juridique"),
    ("S0.m15.a1", "u1", "principes généraux de droit"),
    ("S1", "31", "principes généraux de droit"),
    ("S2a", "31", "principes généraux de droit"),
    ("S2b", "31", "principes généraux de droit"),
    ("S2c", "31", "principes généraux de droit"),
    ("S3", "35", "principes généraux de droit"),
    ("S4", "35", "principes généraux de droit"),
    ("S5", "38", "principes généraux de droit"),
])
def test_article38_chain(corpus, text_id, num, phrase):
    version = next(v for v in corpus["versions"] if v["text_id"] == text_id and v["num"] == num)
    assert phrase in version["fr"].lower()


def test_source_and_body_invariants(corpus):
    ids = set()
    missing = Counter()
    for version in corpus["versions"]:
        assert version["id"] not in ids
        ids.add(version["id"])
        assert version["fr"].strip() and version["paras"]
        assert version["seg_ids"]
        assert not re.search(r"(?m)^\s*(?:Article|Art\.)\s+\d", version["fr"])
        assert not re.search(r"(?m)^\s*(?:Article|Art\.)\s+\d", version["en"])
        for n, para in enumerate(version["paras"], 1):
            assert para["n"] == n and para["id"] == f"{version['id']}#p{n}"
            assert para["seg_id"] is None or para["seg_id"] in version["seg_ids"]
            assert not any(mark in para["fr"] for mark in ("$^{", "# Article", "**"))
        if not version["en"]:
            missing[version["text_id"]] += 1
            assert "en_missing" in version["flags"]
    assert dict(missing) == {"S2a": 26, "S2b": 25, "S2c": 9}
    # No bilingual text has lost an English translation through parsing.
    assert all(v["en"] for v in corpus["versions"] if v["stage"] != "S2")


@pytest.mark.xfail(strict=True, reason="Source conflict: S2b procedure and all S2c are FR-only in the source")
def test_requested_english_coverage(corpus):
    assert all(v["en"] or v["text_id"] == "S2a" for v in corpus["versions"])


def test_four_cue_regressions_and_offsets(corpus):
    segments = {s["id"]: s for s in read_jsonl(paths.SEGMENTS / "segments.jsonl")}
    for cue in corpus["cues"]:
        ev = cue["evidence"]
        raw = segments[ev["seg_id"]][ev["source_field"]]
        assert raw[ev["start"]:ev["end"]] == ev["quote"]
        assert ev["lang"] in {"fr", "en"}
        assert cue["kind"] in {"renumber", "derived_from", "merge", "split", "new"}
    pairs = {(c["from"]["num"], c["to"]["num"], c["evidence"]["seg_id"]) for c in corpus["cues"]}
    assert ("13", "25bis", "s0624.05") in pairs
    assert ("19", "25bis", "s0624.05") in pairs
    assert ("19", "25bis", "s0636.01") in pairs
    assert ("13", "25bis", "s0644.03") in pairs
    assert ("22", "22", "s0623.10") in pairs and ("22", "22bis", "s0623.10") in pairs
    assert (None, "4", "s0279.07") in pairs
    # The reference printed on PDF 298 is in a segment starting on PDF 297.
    assert any(c["to"]["num"] == "4" and segments[c["evidence"]["seg_id"]]["pdf_to"] == 298
               for c in corpus["cues"])
    assert ("50", "47", "s0660.06") in pairs
    assert all((a, b, "s0660.04") in pairs for a, b in [("47", "48"), ("48", "49"), ("49", "50")])
    for cue in corpus["cues"]:
        if cue["evidence"]["seg_id"] in {"s0660.04", "s0660.06"}:
            assert "Article" in cue["context"]["quote"]


def test_ledger_named_votes_and_outcomes(corpus):
    ledger = corpus["m31_ledger"]
    for article, kind, person in [("35", "abstain", "lapradelle"), ("35", "abstain", "hagerup"),
                                  ("34", "against", "ricci-busatti"), ("35", "against", "ricci-busatti")]:
        assert any(r["article"] == article and person in r["named"][kind] for r in ledger)
    assert any(r["article"] == "35" and r["outcome"] == "adopted" for r in ledger)
    assert any(r["article"] == "62" and r["outcome"] == "adopted" for r in ledger)
    for article in ("5", "13", "14", "23"):
        assert any(r["article"] == article and r["outcome"] == "renumbered" for r in ledger)
    assert all("plan as a whole" not in r["quote"] for r in ledger)


def test_build_idempotence_provenance_and_table_isolation(corpus):
    with sqlite3.connect(corpus["db"]) as connection:
        assert connection.execute("SELECT value FROM other_package").fetchone() == ("preserve",)
        assert connection.execute("SELECT COUNT(*) FROM provision_version").fetchone()[0] == len(
            corpus["versions"])
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()
    provenance = json.loads((stage.OUTPUT / "prov.json").read_text())
    assert len(provenance["inputs"]) == 44  # Registry, frozen segments, 42 D01 pages.
    for item in provenance["inputs"]:
        assert hashlib.sha256((paths.ROOT / item["path"]).read_bytes()).hexdigest() == item["sha256"]
    assert provenance["counts"] == corpus["summary"]
    assert provenance["elapsed_seconds"] > 0


def test_routes_on_bare_app(corpus):
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        texts = client.get("/api/provisions/texts")
        assert texts.status_code == 200 and len(texts.json()) == 45
        assert {t["id"] for t in client.get("/api/provisions/texts?stage=S2").json()} == {
            "S2a", "S2b", "S2c"}
        versions = client.get("/api/provisions/texts/S1").json()["versions"]
        assert len(versions) == 57
        assert [v["num_sort"] for v in versions if v["chapter"] == "3"] == sorted(
            v["num_sort"] for v in versions if v["chapter"] == "3")
        assert "principes généraux" in client.get("/api/provisions/versions/S5.a38").json()["fr"].lower()
        assert client.get("/api/provisions/texts/R").json()["versions"] == []
        assert len(client.get("/api/provisions/cues").json()) == len(corpus["cues"])
        filtered = client.get("/api/provisions/cues?kind=renumber&seg_id=s0660.06").json()
        assert filtered and all(c["to"]["num"] == "47" for c in filtered)
        for path in ("texts/absent", "versions/absent", "texts/S1%27%20OR%201=1--"):
            assert client.get(f"/api/provisions/{path}").status_code == 404


def test_unbuilt_api_503(corpus, monkeypatch):
    app = FastAPI()
    app.include_router(router)
    monkeypatch.setattr(paths, "DB", corpus["root"] / "absent.sqlite")
    with TestClient(app) as client:
        assert client.get("/api/provisions/texts").status_code == 503
    assert not paths.DB.exists()


@pytest.mark.parametrize(("label", "num", "note", "body"), [
    ("# **Article 1$^{er}$.**", "1", "", ""),
    ("Art. 17. Une règle.", "17", "", "Une règle."),
    ("Article 25 bis (anciens 13 et 19, alinéa 2)", "25bis", "(anciens 13 et 19, alinéa 2)", ""),
    ("Article 2ter.", "2ter", "", ""),
    ("Article 2 quater.", "2quater", "", ""),
    ("Article premier.", "1", "", ""),
])
def test_heading_grammar(label, num, note, body):
    parsed = heading(label)
    assert (parsed["num"], parsed["note"], parsed["body"]) == (num, note, body)
    assert heading("Il propose l'article 2.") is None
    assert heading("Article 11 du Projet: commentaire") is None


def test_chapters_paragraphs_and_numbered_items():
    text = {"id": "test", "src": "pv", "stage": "S1", "authors": ["author"], "meeting": 1}
    labels = [("CHAPITRE I.", "CHAPTER I."), ("Organisation", "Organisation"),
              ("Article 1er.", "Article 1."), ("Règle.", "Rule."),
              ("1. Premier.\n2. Deuxième.", "1. First.\n2. Second."),
              ("CHAPITRE III.", "CHAPTER III."), ("Procédure", "Procedure"),
              ("Article 1.\nAutre règle.", "Article 1.\nOther rule.")]
    rows = [{"id": f"test.{i}", "fr": fr, "en": en, "pdf_from": 1, "pdf_to": 1, "kind": "text"}
            for i, (fr, en) in enumerate(labels)]
    versions, warnings = extract_text(text, rows)
    assert not warnings
    assert [v["id"] for v in versions] == ["test.c1.a1", "test.c3.a1"]
    assert len(versions[0]["paras"]) == 2
    assert versions[0]["paras"][1]["fr"] == "1. Premier.\n2. Deuxième."
    assert versions[1]["fr"] == "Autre règle."


def test_cue_grammar_and_false_positives():
    samples = ["Article 7 devient Article 9.", "Article 8 sera numéroté 10.",
               "Article 11 was previously 3.", "Article 12 becomes 14.",
               "Le juge de l'article 10 devient indésirable."]
    rows = [{"id": f"test.{i}", "meeting": 1, "fr_md": sample, "en_md": "", "full_md": ""}
            for i, sample in enumerate(samples)]
    cues = harvest(rows)
    assert len(cues) == 4
    assert {(c["from"]["num"], c["to"]["num"]) for c in cues} == {
        ("7", "9"), ("8", "10"), ("3", "11"), ("12", "14")}


def test_view_stages_languages_sources_cues_and_errors():
    """Exercise the exported view with a minimal DOM and its public API injection point."""
    script = r"""
import assert from 'node:assert/strict';
class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.attrs = {}; this.dataset = {}; this._text = '';
  }
  set textContent(value) { this._text = value; this.children = []; }
  get textContent() {
    // Text pieces join directly, as in the DOM; a space separates two elements (for readable matching).
    const sep = (c, i) => (i && c.tag !== '#text' && this.children[i - 1].tag !== '#text' ? ' ' : '');
    return this._text + this.children.map((c, i) => sep(c, i) + c.textContent).join('');
  }
  set innerHTML(value) { throw new Error('Unsafe HTML insertion: ' + value); }
  append(...items) { this.children.push(...items.map(textNode)); }
  replaceChildren(...items) { this._text = ''; this.children = items.map(textNode); }
  contains(node) { return this === node || this.children.some(c => c.contains(node)); }
  setAttribute(name, value) { this.attrs[name] = value; }
  addEventListener(name, fn) { this[name] = fn; }
  scrollIntoView() {}
}
// Like the DOM, append() accepts strings and turns them into text nodes.
const textNode = item => {
  if (typeof item !== 'string') return item;
  const node = new Node('#text'); node._text = item; return node;
};
globalThis.document = { createElement: tag => new Node(tag) };
globalThis.location = { href: 'http://localhost/?dl=both#/prov' };
const { render } = await import('./src/pv1920/web/js/views/provisions.js');
const { state } = await import('./src/pv1920/web/js/state.js');
const all = node => [node, ...node.children.flatMap(all)];
const find = (root, tag, text) => all(root).find(n => n.tag === tag && n.textContent.includes(text));
const version = { id: 'S4.a35', text_id: 'S4', heading_fr: 'Article 35.', heading_en: 'Article 35.',
  chapter: '2', chapter_title_fr: 'Compétence', num: '35', flags: [], meeting: 32,
  paras: [{ id: 'S4.a35#p1', fr: 'Texte français', en: 'English text', seg_id: 's0690.04' }] };
const api = { provisions: {
  texts: async () => [{ id: 'S4', stage: 'S4', title: 'Final', n_versions: 1, authors: [] },
    { id: 'S0.m13.a3', stage: 'S0', title: 'Draft', n_versions: 1, authors: ['descamps'] }],
  text: async () => ({ versions: [version] }), version: async () => version,
  cues: async () => [{ kind: 'renumber', from: { num: '50' }, to: { num: '47' }, meeting: 31,
    evidence: { quote: '<script>quoted source</script>', lang: 'en', seg_id: 's0660.06' } }],
} };
const root = new Node('main');
state.dl = 'both';
await render(root, state, api);
assert.equal(all(root).filter(n => n.tag === 'h3' && /^S\d$/.test(n.textContent)).length, 6);
assert(find(root, 'h4', 'descamps'));
const details = all(root).find(n => n.tag === 'details' && n.textContent.includes('S4'));
details.open = true;
await details.toggle();
await find(details, 'button', 'Article 35.').onclick();
assert(find(root, 'p', 'Texte français'));
assert(find(root, 'p', 'English text'));
assert(find(root, 'a', 's0690.04').href.endsWith('#/m/32/s0690.04'));
await find(root, 'button', 'Cues').onclick();
assert(find(root, 'blockquote', '<script>quoted source</script>'));
assert(find(root, 'a', 's0660.06').href.endsWith('#/m/31/s0660.06'));
state.dl = 'en';
await render(root, state, api);
const enDetails = all(root).find(n => n.tag === 'details' && n.textContent.includes('S4'));
enDetails.open = true;
await enDetails.toggle();
await find(enDetails, 'button', 'Article 35.').onclick();
assert(find(root, 'p', 'English text'));
assert(!find(root, 'p', 'Texte français'));
await render(root, state, { provisions: { texts: async () => { throw new Error('Build unavailable'); } } });
assert(root.textContent.includes('Build unavailable'));
"""
    result = subprocess.run(["node", "--input-type=module", "-e", script], cwd=paths.ROOT,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
