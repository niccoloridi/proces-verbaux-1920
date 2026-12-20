"""Exercise the browser adapter in Node, with fixture data and a local search test double."""

import shutil
import subprocess

import pytest

from pv1920.export.stage import TEMPLATES


def test_fetch_adapter_search_related_and_thesaurus():
    if not shutil.which("node"):
        pytest.skip("Node is not installed")
    script = r"""
const assert = require('node:assert/strict');
require(process.argv[1]);
const {install} = globalThis.PVStatic;
const cfg = {data: 'https://data.example/data', pages: 'https://data.example/pages'};
const docs = [
  {id: 's1', meeting: 15, doc: 'minutes', text_fr: 'Cour & état <script>', text_en: 'Court & state'},
  {id: 's2', meeting: 2, doc: 'minutes', text_fr: 'Cour indépendante', text_en: 'Independent court'},
  {id: 's3', meeting: null, doc: 'front', text_fr: 'Autre organisation', text_en: 'Other organisation'}
];
const fixtures = {
  '/thesaurus/counts.json': {edition: {c1: {direct_count: 1, propagated_count: 2}},
                            printed: {c1: {direct_count: 1, propagated_count: 1}}},
  '/search/fr.json': {docs}, '/search/en.json': {docs},
  '/similar/s1.json': {both: [{seg_id: 's3'}], fr: [{seg_id: 's2'}], en: [{seg_id: 's3'}]},
  '/similar/s2.json': {both: [], fr: [], en: []},
  '/documents.json': [{id: 'd1', meeting: 15, kind: 'proposal', authors: ['a'], phase: 'p1'},
                      {id: 'd2', meeting: 2, kind: 'speech', authors: ['b'], phase: 'p2'}],
  '/thesaurus/labels.json': [{id: 'c1', pref_fr: 'Cour', pref_en: 'Court',
                             label_alt_en: ['Tribunal'], broader: []},
                            {id: 'c2', pref_fr: 'Organisation', pref_en: 'Organisation', broader: ['c1']}],
  '/thesaurus/concepts/c1/all.json': {id: 'c1', groups: [{meeting: 15, section: '15', passages: [
    {seg_id: 's1', meeting: 15, texts: {fr: 'Cour'}, highlighted: {fr: '<mark>Cour</mark>'},
     evidence: [{lang: 'fr', start: 0, end: 4}, {printed: 'Index 1920'}],
     speaker: {speaker_id: 'a', name: 'A', role: 'member'}}]}]},
  '/thesaurus/concepts/c2/all.json': {id: 'c2', groups: [{meeting: 2, section: '2', passages: [
    {seg_id: 's2', meeting: 2, texts: {fr: 'Cour'}, evidence: [{lang: 'fr', start: 0, end: 4}]}]}]},
};
let built = 0;
// The external library is not available in the test runner: verify its exact adapter contract.
globalThis.MiniSearch = class {
  constructor(options) {
    assert.deepEqual(options.fields, ['text']);
    assert.deepEqual(options.storeFields, ['id', 'meeting', 'snippet']);
    assert.equal(options.processTerm('ÉTAT'), 'etat'); this.fold = options.processTerm; built++;
  }
  addAll(rows) { this.rows = rows; }
  search(query, options) {
    assert.deepEqual(options, {prefix: true, fuzzy: 0.2});
    return this.rows.filter(row => this.fold(row.text).includes(this.fold(query)))
      .map((row, i) => ({id: row.id, score: 5 - i}));
  }
};
globalThis.fetch = async url => {
  const path = String(url).slice(cfg.data.length);
  return new Response(JSON.stringify(fixtures[path] || {detail: 'missing'}),
                      {status: fixtures[path] ? 200 : 404});
};
install(cfg);
async function read(path) { const r = await fetch(path); assert.equal(r.status, 200); return r.json(); }
(async () => {
  assert.equal(built, 0);
  assert.deepEqual(await read('/api/documents?kind=proposal&m=14-16&author=a&phase=p1'),
                   [fixtures['/documents.json'][0]]);
  const exact = await read('/api/search?q=etat&lang=fr&mode=exact');
  assert.equal(exact[0].seg_id, 's1'); assert.equal(exact[0].match, 'lexical');
  assert.match(exact[0].snippet_fr, /<mark>état<\/mark>/);
  assert.match(exact[0].snippet_fr, /&lt;script&gt;/);
  assert.equal(exact[0].ranks, undefined); assert.equal(exact[0].score, undefined);
  const hybrid = await read('/api/search?q=cour&lang=fr&mode=hybrid');
  assert(hybrid.some(hit => hit.seg_id === 's2' && hit.match === 'both'));
  const both = await read('/api/search?q=cour&lang=both&mode=hybrid');
  assert(both.some(hit => hit.seg_id === 's3' && hit.match === 'related'));
  assert.deepEqual((await read('/api/search?q=cour&lang=fr&mode=exact&m=15')).map(hit => hit.seg_id), ['s1']);
  assert.deepEqual((await read('/api/search/similar/s1?lang=fr&m=1-3')).map(hit => hit.seg_id), ['s2']);
  assert.equal((await read('/api/search/similar/s1?lang=en&m=1-3')).length, 0);
  const labels = await read('/api/thesaurus/search?q=tribunal&passages=false');
  assert.equal(labels.concepts[0].id, 'c1'); assert.deepEqual(labels.passages, []);
  const expanded = await read('/api/thesaurus/concepts/c1?descendants=true');
  assert.equal(expanded.direct_count, 1); assert.equal(expanded.propagated_count, 2);
  assert.equal(expanded.passage_count, 2); assert.equal(expanded.histogram[14].count, 1);
  assert.equal(expanded.members[0].id, 'a');
  const printed = await read('/api/thesaurus/concepts/c1?source=printed');
  assert.equal(printed.groups[0].passages[0].highlighted.fr, 'Cour');
  assert.equal(printed.passage_count, 1); assert.equal(printed.groups[0].passages[0].evidence.length, 1);
  const missing = await fetch('/api/absent'); assert.equal(missing.status, 404);
  assert.deepEqual(await missing.json(), {detail: 'Not available in this edition'});
  assert.equal((await fetch('/api/meetings/99')).status, 404);
  assert.equal((await fetch('/api/search?q=x&mode=bad')).status, 422);
  assert.equal((await fetch('/api/documents', {method: 'POST'})).status, 404);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run(
        ["node", "-e", script, str((TEMPLATES / "static-shim.js").resolve())], check=True, text=True
    )
