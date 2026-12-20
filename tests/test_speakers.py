"""Speakers: grammar, boundary/presence invariants, idempotence, and the isolated router."""

import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pv1920 import paths
from pv1920.server.routes_speakers import router
from pv1920.speakers import stage
from pv1920.speakers.cues import detect_cue, fold
from pv1920.speakers.roster import attendance, load_roster
from pv1920.speakers.turns import build_turns


@pytest.mark.parametrize(("text", "lang", "person"), [
    ("Le PRESIDENT partage l'avis…", "fr", "descamps"),
    ("Le PRÉSIDENT partage l'avis…", "fr", "descamps"),
    ("LE PRESIDENT déclare…", "fr", "descamps"),
    ("THE PRESIDENT then read Article 18", "en", "descamps"),
    ("M. DE LAPRADELLE désapprouve…", "fr", "lapradelle"),
    ("LORD PHILLIMORE constate…", "fr", "phillimore"),
    ("Mr. ROOT propose…", "fr", "root"),
    ("M. le JONKHEER VAN KARNEBEEK prononce", "fr", "karnebeek"),
    ("M. RICCI BUSATTI", "fr", "ricci-busatti"),
    ("M. RICCI-BUSATTI replied", "en", "ricci-busatti"),
    ("M. LÉON BOURGEOIS salue", "fr", "bourgeois"),
    ("Dr. SCOTT replied", "en", "scott"),
    ("Le Docteur SCOTT répond", "fr", "scott"),
    ("M. HAMMARSKJÖLD répond", "fr", "hammarskjold"),
    ("M. PHILLlMORE constate", "fr", "phillimore"),
    ("M. PHILIMORE constate", "fr", "phillimore"),
    ("Dès l'ouverture de la séance, M. le JONKHEER VAN KARNEBEEK prononce", "fr", "karnebeek"),
    ("During the discussion LORD PHILLIMORE said", "en", "phillimore"),
    ("Selon M. HAGERUP on se trouve en présence de deux questions", "fr", "hagerup"),
])
def test_cues(text, lang, person):
    cue = detect_cue(text, lang)
    assert cue and cue.person_id == person
    assert text[cue.start:cue.end] == cue.form and cue.end <= 120
    assert cue.preposed == (cue.start > 0)


@pytest.mark.parametrize("text", [
    "M. de Lapradelle constate ensuite…", "la proposition de M. Ricci-Busatti",
    "Présidence de M. le BARON DESCAMPS", "BARON DESCAMPS in the chair.",
    "Sont présents: M. ROOT et M. ADATCI", "Present: M. ROOT and M. ADATCI",
    "La proposition de M. ROOT est rejetée.", "M. Ricci-Busatti propose…",
    "Pour donner satisfaction à l'opposition de M. ADATCI, qui voudrait retourner au texte…",
    "M. ROOTER propose…", "La parole est à " + "x" * 120 + ", M. ROOT répond",
    "Le Président:", "The President:",
])
def test_non_cues(text):
    assert detect_cue(text, "fr") is None
    assert detect_cue(text, "en") is None


def segment(n, fr, en="", *, kind="text", doc="minutes", meeting=15):
    return {"id": f"s9999.{n:02d}", "meeting": meeting, "doc": doc, "kind": kind,
            "pdf_from": 9999, "ord": n, "fr_text": fr, "en_text": en, "full_text": ""}


def test_boundaries_capacity_collective_subturns_and_repair():
    segments = [
        segment(1, "Le PRESIDENT commence", "The PRESIDENT began"),
        segment(2, "M. de Lapradelle répond au Président.", "M. de Lapradelle replied to the President."),
        segment(3, "M. DE LAPRADELLE constate", "M. DE LAPRADELLE stated"),
        segment(4, "M. de Lapradelle déclare son accord.", "M. de Lapradelle stated his agreement."),
        segment(5, "M. le BARON DESCAMPS propose", "BARON DESCAMPS proposed"),
        segment(6, "Cette proposition est mise aux voix et adoptée.", "The proposal was put to the vote."),
        segment(7, "Suite sans attribution.", "Unattributed continuation."),
        segment(8, "Un titre", "A heading", kind="title"),
        segment(9, "Sans indice.", "No cue."),
        segment(10, "Mr. ROOT répond", "M. ADATCI replied"),
        segment(11, "M. BEVILAQUA parle", "M. BEVILAQUA spoke"),
        segment(12, "M. ROOT dit que le texte est adopté.", "Mr. ROOT said the draft was adopted."),
        segment(13, "La séance est levée", "The meeting adjourned"),
        segment(14, "(signé) DESCAMPS", "(signed) DESCAMPS"),
        segment(15, "M. ADATCI annexe", "M. ADATCI annex", doc="annex"),
    ]
    turns, repair, _ = build_turns(segments, load_roster())
    by_seg = {sid: t for t in turns for sid in t["seg_ids"]}
    assert by_seg["s9999.01"]["capacity"] == "chair"
    assert by_seg["s9999.01"] is by_seg["s9999.02"]
    assert by_seg["s9999.02"]["flags"] == ["subturn_candidate"]
    assert by_seg["s9999.03"] is by_seg["s9999.04"]
    assert "subturn_candidate" not in by_seg["s9999.04"]["flags"]
    assert by_seg["s9999.05"]["capacity"] == "member"
    assert by_seg["s9999.06"]["speaker_id"] == "collective"
    assert by_seg["s9999.06"]["conf"] == "inferred"
    assert by_seg["s9999.07"]["speaker_id"] is None
    assert by_seg["s9999.07"] is not by_seg["s9999.09"]
    assert by_seg["s9999.10"]["speaker_id"] == "root"
    assert by_seg["s9999.10"]["orig_lang"] == "en"
    assert "fr_en_disagree" in by_seg["s9999.10"]["flags"]
    assert "absent_speaker" in by_seg["s9999.11"]["flags"]
    assert by_seg["s9999.12"]["speaker_id"] == "root"
    assert all(f"s9999.{n:02d}" not in by_seg for n in (8, 13, 14, 15))
    dispute = next(r for r in repair if r["seg_id"] == "s9999.10")
    assert dispute["fr_cue"]["person_id"] == "root" and dispute["en_cue"]["person_id"] == "adatci"
    assert dispute["context_ids"] == ["s9999.09", "s9999.10", "s9999.11"]


def test_missing_witness_and_meeting_reset():
    turns, repair, _ = build_turns([
        segment(1, "", "Mr. ROOT said", meeting=1),
        segment(2, "Un nouveau sujet", "A new subject", meeting=2),
    ], load_roster())
    assert turns[0]["speaker_id"] == "root" and turns[0]["flags"] == ["fr_en_disagree"]
    assert turns[1]["conf"] == "unresolved" and turns[1]["id"] == "m02.t001"
    assert len(repair) == 2
    assert fold("RICCI-BUSATTI") == fold("Ricci Busatti")


def test_english_chair_evidence_and_absent_witness():
    turns, repair, _ = build_turns([
        segment(1, "M. le BARON DESCAMPS déclare", "The PRESIDENT stated"),
        segment(2, "Mr. ROOT répond", "M. BEVILAQUA replied"),
    ], load_roster())
    assert turns[0]["capacity"] == "chair" and turns[0]["flags"] == []
    assert turns[1]["flags"] == ["absent_speaker", "fr_en_disagree"]
    assert repair[0]["en_cue"]["person_id"] == "bevilaqua"


@pytest.fixture(scope="module")
def built():
    # All test products stay inside the package's permitted build directory.
    stage.OUTPUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=stage.OUTPUT, prefix="tests-") as directory:
        root = Path(directory)
        db = root / "pv.sqlite"
        with sqlite3.connect(f"{paths.DB.resolve().as_uri()}?mode=ro", uri=True) as source, \
                sqlite3.connect(db) as target:
            source.backup(target)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(stage, "OUTPUT", root)
            patch.setattr(paths, "DB", db)
            summary = stage.run()
            app = FastAPI()
            app.state.db = db
            app.include_router(router)
            with TestClient(app) as client:
                yield root, db, summary, client


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_corpus_presence_sequence_and_coverage(built):
    root, db, summary, _ = built
    turns = read_rows(root / "turns.jsonl")
    roster = load_roster()
    present = {m["n"]: attendance(m) for m in roster["meetings"]}
    for t in turns:
        assert re.fullmatch(r"m\d{2}\.t\d{3}", t["id"])
        assert t["speaker_id"] is None or t["speaker_id"] in present[t["meeting"]] or \
            "absent_speaker" in t["flags"]
        assert not (t["speaker_id"] == "lapradelle" and t["meeting"] in {11, 12})
        assert not (t["speaker_id"] == "fernandes" and t["meeting"] < 9)
    by_seg = {s: t for t in turns for s in t["seg_ids"]}
    assert [by_seg[f"s0345.{i:02d}"]["speaker_id"] for i in range(1, 5)] == [
        "descamps", "lapradelle", "lapradelle", "phillimore"]
    assert by_seg["s0345.02"] is by_seg["s0345.03"]
    assert by_seg["s0345.01"]["capacity"] == "chair"
    assert summary["disagreement_rate"] < .02
    assert len(by_seg) == summary["turn_segments"]
    assert sum(summary["turns_per_meeting"].values()) == len(turns)
    with sqlite3.connect(db) as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("SELECT COUNT(*) FROM turn_segment ts JOIN segment s ON ts.seg_id=s.id "
                                  "WHERE s.doc!='minutes' OR s.kind='title'").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM person").fetchone()[0] == 17
    queued = {r["seg_id"] for r in read_rows(root / "repair_queue.jsonl")}
    assert all(t["seg_ids"][0] in queued for t in turns if t["conf"] == "unresolved")


def test_idempotence_provenance_and_wp1_preservation(built):
    root, db, summary, _ = built
    first = [(root / name).read_bytes() for name in ("turns.jsonl", "repair_queue.jsonl")]
    def base_digest():
        with sqlite3.connect(db) as connection:
            tables = ("meeting", "annex", "page", "segment", "note", "meta")
            rows = {table: connection.execute(f"SELECT * FROM {table}").fetchall() for table in tables}
            return hashlib.sha256(json.dumps(rows).encode()).hexdigest()
    before = base_digest()
    assert stage.run() == summary
    assert before == base_digest()
    assert [(root / name).read_bytes() for name in ("turns.jsonl", "repair_queue.jsonl")] == first
    provenance = json.loads((root / "prov.json").read_text())
    assert provenance["elapsed_seconds"] > 0 and provenance["counts"] == summary
    for item in provenance["inputs"]:
        assert hashlib.sha256((paths.ROOT / item["path"]).read_bytes()).hexdigest() == item["sha256"]


def test_api_counts_profiles_turns_and_errors(built):
    _, db, _, client = built
    response = client.get("/api/speakers/persons")
    assert response.status_code == 200
    people = {p["id"]: p for p in response.json()}
    assert len(people) == 17 and people["bevilaqua"]["turns"] == 0
    profile = client.get("/api/speakers/persons/root").json()
    assert profile["orig_lang"] == "en" and len(profile["presence"]) == 35
    assert sum(profile["turns_per_meeting"]) == profile["turns"] == len(profile["turn_list"])
    for lang in ("fr", "en"):
        assert sum(m[lang] for m in profile["words_per_meeting"]) == profile[f"words_{lang}"]
    for t in profile["turn_list"]:
        assert len(t["snippet_fr"]) <= 200 and len(t["snippet_en"]) <= 200 and t["seg_ids"]
    fernandes = client.get("/api/speakers/persons/fernandes").json()
    assert all(p["kind"] == "absent" for p in fernandes["presence"][:8])
    assert fernandes["presence"][9]["kind"] == "partial" and fernandes["presence"][9]["note"]
    lapradelle = client.get("/api/speakers/persons/lapradelle").json()
    assert all(p["kind"] == "absent" and p["turns"] == 0 for p in lapradelle["presence"][10:12])
    meeting = client.get("/api/speakers/meetings/15/turns")
    assert meeting.status_code == 200 and all(t["meeting"] == 15 for t in meeting.json())
    with sqlite3.connect(db) as connection:
        count = connection.execute("SELECT COUNT(*) FROM turn WHERE meeting=15").fetchone()[0]
        assert len(meeting.json()) == count
    assert client.get("/api/speakers/persons/unknown").status_code == 404
    assert client.get("/api/speakers/persons/'%20OR%201=1--").status_code == 404
    assert client.get("/api/speakers/meetings/99/turns").status_code == 404
    assert client.get("/api/speakers/meetings/invalid/turns").status_code == 422


def test_api_missing_stage_database():
    app = FastAPI()
    app.state.db = stage.OUTPUT / "does-not-exist.sqlite"
    app.include_router(router)
    with TestClient(app) as client:
        assert client.get("/api/speakers/persons").status_code == 503
    assert not app.state.db.exists()


def test_members_view_runtime(built):
    """Exercise DOM output and navigation with Node, without adding browser dependencies."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required for the view runtime check")
    _, _, _, client = built
    fixture = {"persons": client.get("/api/speakers/persons").json(),
               "root": client.get("/api/speakers/persons/root").json(),
               "fernandes": client.get("/api/speakers/persons/fernandes").json()}
    script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {pathToFileURL} from 'node:url';
const fixture = JSON.parse(fs.readFileSync(0, 'utf8'));
class Node {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.dataset = {}; this.style = {};
    this.attributes = {}; this.events = {}; this.classes = new Set(); this._text = '';
    this.classList = {add: (...values) => values.forEach(value => this.classes.add(value))};
  }
  set className(value) { this.classes = new Set(value.split(' ')); }
  get className() { return [...this.classes].join(' '); }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; this._text = ''; }
  setAttribute(name, value) { this.attributes[name] = value; }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(name, fn) { this.events[name] = fn; }
  get firstChild() { return this.children[0]; }
}
globalThis.document = {createElement: tag => new Node(tag), createTextNode: text => {
  const node = new Node('#text'); node.textContent = text; return node;
}};
globalThis.location = {href: 'http://localhost/?topic=retained&dl=both#/who', hash: '#/who'};
const base = pathToFileURL(process.cwd() + '/src/pv1920/web/js/');
const {render, speakerChip, speakersApi} = await import(new URL('views/members.js', base));
const {state} = await import(new URL('state.js', base));
Object.assign(state, {dl: 'both', topic: 'retained'});
const api = {speakers: {persons: async () => fixture.persons, person: async id => {
  if (!fixture[id]) throw new Error('Person not found'); return fixture[id];
}}};
const root = new Node('main');
function all(node, predicate) {
  return [...(predicate(node) ? [node] : []), ...node.children.flatMap(child => all(child, predicate))];
}
const cls = name => all(root, node => node.classes.has(name));
await render(root, state, api);
assert.equal(cls('member-card').length, 17);
assert.ok(root.textContent.includes('Members and speakers'));
assert.ok(all(root, n => n.href?.includes('topic=retained')).length >= 17);
location.hash = '#/who/root';
await render(root, state, api);
assert.equal(cls('presence-strip')[0].children.length, 35);
assert.equal(cls('turns-strip')[0].children.length, 35);
assert.equal(cls('member-turns')[0].children.length, fixture.root.turn_list.length);
assert.ok(cls('turn-snippet').some(n => n.lang === 'fr'));
assert.ok(cls('turn-snippet').some(n => n.lang === 'en'));
assert.ok(all(root, n => n.dataset.route?.startsWith('/m/') && n.dataset.route.includes('/s')).length);
const select = all(root, n => n.tagName === 'select')[0];
select.value = 'fernandes'; select.events.change();
assert.ok(all(root, n => n.dataset.route === '/who/root,fernandes' && !n.hidden).length);
location.hash = '#/who/root,fernandes';
state.dl = 'en';
await render(root, state, api);
assert.equal(cls('member-profile').length, 2);
assert.equal(cls('presence-strip').length, 2);
assert.equal(cls('presence-partial').length, 1);
assert.equal(cls('turns-strip').length, 2);
assert.ok(cls('presence-absent').length >= 8);
assert.ok(cls('turn-snippet').every(n => n.lang === 'en'));
assert.ok(!root.textContent.includes('Mots consignés'));
location.hash = '#/who/root'; state.dl = 'fr';
await render(root, state, api);
assert.ok(cls('turn-snippet').every(n => n.lang === 'fr'));
assert.ok(root.textContent.includes('Mots consignés'));
const unknown = speakerChip({speaker_id: null, conf: 'unresolved', flags: []});
assert.equal(unknown.tagName, 'span'); assert.ok(unknown.className.includes('unresolved'));
const inferred = speakerChip({speaker_id: 'collective', conf: 'inferred', orig_lang: 'fr', flags: []});
assert.ok(inferred.className.includes('inferred')); assert.ok(inferred.title.includes('déduite'));
assert.ok(speakerChip(fixture.root.turn_list[0]).textContent.includes('EN'));
location.hash = '#/who/missing';
await render(root, state, api);
assert.ok(root.textContent.includes('Person not found')); assert.ok(!root.attributes['aria-busy']);
let finish;
location.hash = '#/who/root';
const delayed = {...api.speakers, person: () => new Promise(r => {finish=r;})};
const pending = render(root, state, {speakers: delayed});
await new Promise(r => setImmediate(r));
location.hash = '#/who';
await render(root, state, api);
finish(fixture.root); await pending;
assert.equal(cls('member-card').length, 17); // A stale profile must not replace the newer list.
globalThis.fetch = async () => ({ok: false, status: 503, json: async () => ({detail:'Run speakers'})});
await assert.rejects(speakersApi.persons, /Run speakers/);
console.log('Members list/profile/compare, FR/EN/both, navigation, uncertainty, race and API errors passed.');
"""
    result = subprocess.run([node, "--input-type=module", "-e", script], input=json.dumps(fixture),
                            text=True, capture_output=True, cwd=paths.ROOT, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
