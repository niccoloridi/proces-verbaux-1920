"""Documents corpus acceptance, build isolation, API filters and view interactions."""

import hashlib
import json
import sqlite3
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pv1920 import paths
from pv1920.documents import stage
from pv1920.server.routes_documents import router


@pytest.fixture(scope='module')
def corpus():
    stage.OUTPUT.mkdir(parents=True, exist_ok=True)
    source = paths.DB
    with tempfile.TemporaryDirectory(dir=stage.OUTPUT, prefix='test-') as directory:
        directory = Path(directory)
        db = directory / 'pv.sqlite'
        with sqlite3.connect(source) as original, sqlite3.connect(db) as target:
            original.backup(target)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(paths, 'DB', db)
            patch.setattr(stage, 'OUTPUT', directory / 'products')
            patch.setattr(stage, 'OVERRIDES', directory / 'absent.yaml')
            with sqlite3.connect(db) as connection:
                connection.execute('CREATE TABLE documents_test_sentinel (value TEXT)')
                connection.execute("INSERT INTO documents_test_sentinel VALUES ('preserve')")
            first = stage.run()
            before = (stage.OUTPUT / 'documents.jsonl').read_bytes()
            provenance = json.loads((stage.OUTPUT / 'prov.json').read_text())
            second = stage.run()
            assert first == second
            assert before == (stage.OUTPUT / 'documents.jsonl').read_bytes()
            assert provenance['database_inputs'] == json.loads(
                (stage.OUTPUT / 'prov.json').read_text())['database_inputs']
            yield {'db': db, 'root': directory, 'summary': second,
                   'records': [json.loads(line) for line in before.decode().splitlines()]}


def test_corpus_acceptance(corpus):
    records = {r['id']: r for r in corpus['records']}
    annexes = [r for r in records.values() if r['annex_id']]
    interventions = [r for r in records.values() if r['turn_id']]
    assert len(annexes) >= 74
    assert len(interventions) >= 15
    for identifier, person in [('m1.a1', 'karnebeek'), ('m1.a2', 'bourgeois')]:
        assert records[identifier]['kind'] == 'speech'
        assert records[identifier]['delivered_by'] == person
        assert records[identifier]['authors'] == [person]
    assert records['m13.a1']['kind'] == 'draft'
    assert set(records['m13.a1']['authors']) == {'root', 'phillimore'}
    assert records['m34.a1']['kind'] == 'report'
    assert records['m2.a7']['kind'] in {'memo', 'reference'}
    assert records['m2.a7']['title_fr'].lower().startswith('tableau synoptique')
    assert records['m2.a7']['title_en'].lower().startswith('synopsis')
    assert records['m11.a5']['kind'] == 'letter'
    assert records['m11.a5']['authors'] == ['albert-thomas']
    assert records['m11.a5']['author_details'] == [
        {'id': 'albert-thomas', 'name': 'Albert Thomas', 'roster': False}]
    assert records['m15.a3']['kind'] == 'reference_plan'
    assert records['m28.a1']['lang'] == 'fr-only'
    assert records['m28.a1']['stage'] == 'S2'
    assert records['m28.a1']['text_id'] == 'S2a'
    for identifier, expected in [('m14.a3', ['altamira']), ('m19.a1', ['ricci-busatti']),
                                 ('m23.a4', ['ricci-busatti']), ('m12.a3', ['ricci-busatti']),
                                 ('m19.a2', ['phillimore'])]:
        assert records[identifier]['authors'] == expected
    assert len(records) == len(corpus['records'])
    assert corpus['summary']['by_kind'] == dict(Counter(r['kind'] for r in records.values()))
    assert corpus['summary']['intervention_ids'] == [r['id'] for r in interventions]
    report = json.loads((stage.OUTPUT / 'report.json').read_text())
    assert [r['id'] for r in report['intervention_list']] == corpus['summary']['intervention_ids']
    assert [r['id'] for r in report['unattributed_documents']] == corpus['summary']['unattributed']


def test_sources_and_selection(corpus):
    with sqlite3.connect(corpus['db']) as connection:
        connection.row_factory = sqlite3.Row
        assert not connection.execute('PRAGMA foreign_key_check(document)').fetchall()
        assert not connection.execute('PRAGMA foreign_key_check(document_author)').fetchall()
        for record in corpus['records']:
            segment = connection.execute('SELECT * FROM segment WHERE id=?', (record['seg_id'],)).fetchone()
            assert segment and segment['meeting'] == record['meeting']
            assert record['pdf_from'] <= segment['pdf_from'] <= record['pdf_to']
            assert record['phase']
            assert '**' not in record['title_fr'] and '#' not in record['title_fr']
            if record['turn_id']:
                turn = connection.execute('SELECT * FROM turn WHERE id=?', (record['turn_id'],)).fetchone()
                first = connection.execute(
                    'SELECT seg_id FROM turn_segment WHERE turn_id=? ORDER BY ord LIMIT 1',
                    (turn['id'],)).fetchone()[0]
                assert record['seg_id'] == first and segment['doc'] == 'minutes'
                assert (turn['words_fr'] >= 450 or
                        (turn['speaker_id'] == 'root' and turn['words_en'] >= 450) or
                        stage.speech_cue(dict(segment)))
                assert record['authors'] == ([turn['speaker_id']] if turn['speaker_id'] else [])
        expected = {r[0] for r in connection.execute(
            "SELECT t.id FROM turn t JOIN turn_segment ts ON ts.turn_id=t.id AND ts.ord=1 "
            "JOIN segment s ON s.id=ts.seg_id WHERE s.doc='minutes' AND "
            "(t.words_fr>=450 OR (t.speaker_id='root' AND t.words_en>=450))")}
        assert expected <= set(corpus['summary']['intervention_ids'])


def test_provenance_and_isolation(corpus):
    provenance = json.loads((stage.OUTPUT / 'prov.json').read_text())
    assert provenance['counts'] == corpus['summary']
    assert provenance['elapsed_seconds'] > 0
    for item in provenance['inputs']:
        assert hashlib.sha256((paths.ROOT / item['path']).read_bytes()).hexdigest() == item['sha256']
    with sqlite3.connect(corpus['db']) as connection:
        connection.row_factory = sqlite3.Row
        assert connection.execute('SELECT value FROM documents_test_sentinel').fetchone()[0] == 'preserve'
        for item in provenance['database_inputs']:
            table = item['table']
            order = {'annex': 'pdf, id', 'meeting': 'n', 'page': 'pdf', 'segment': 'ord',
                     'turn': 'meeting, n', 'turn_segment': 'turn_id, ord', 'person': 'id'}[table]
            rows = [dict(r) for r in connection.execute(f'SELECT * FROM {table} ORDER BY {order}')]
            assert len(rows) == item['rows']
            assert hashlib.sha256(stage.dumps(rows).encode()).hexdigest() == item['sha256']


def test_overrides_applied_last_and_validated(corpus, monkeypatch):
    override = corpus['root'] / 'documents.yaml'
    override.write_text('documents:\n  m01.a1:\n    title_fr: Titre corrigé\n    authors: [root]\n'
                        '    delivered_by: root\n', encoding='utf-8')
    monkeypatch.setattr(stage, 'OVERRIDES', override)
    monkeypatch.setattr(stage, 'OUTPUT', corpus['root'] / 'override-products')
    # Use a separate DB so later API/corpus checks retain the unmodified corpus.
    db = corpus['root'] / 'override.sqlite'
    with sqlite3.connect(corpus['db']) as source, sqlite3.connect(db) as target:
        source.backup(target)
    monkeypatch.setattr(paths, 'DB', db)
    stage.run()
    with sqlite3.connect(db) as connection:
        record = json.loads(connection.execute("SELECT data FROM document WHERE id='m1.a1'").fetchone()[0])
        assert record['title_fr'] == 'Titre corrigé'
        assert record['authors'] == ['root'] and record['delivered_by'] == 'root'
        assert record['author_details'][0]['name'] == 'Elihu Root'
        original = connection.execute('SELECT data FROM document ORDER BY id').fetchall()
    provenance = json.loads((stage.OUTPUT / 'prov.json').read_text())
    assert any(i['path'].endswith('documents.yaml') for i in provenance['inputs'])
    override.write_text('documents: [{id: m01.a1, seg_id: absent}]')
    with pytest.raises(ValueError, match='Invalid source segment'):
        stage.run()
    with sqlite3.connect(db) as connection:
        assert connection.execute('SELECT data FROM document ORDER BY id').fetchall() == original
    override.write_text('documents: [{id: absent, kind: speech}]')
    with pytest.raises(ValueError, match='unknown document'):
        stage.run()
    override.write_text('documents: [{id: m1.a1}, {id: m1.a1}]')
    with pytest.raises(ValueError, match='Duplicate'):
        stage.read_overrides(override)


def test_api_filters_detail_and_failure(corpus, monkeypatch):
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get('/api/documents')
        assert response.status_code == 200 and len(response.json()) == len(corpus['records'])
        for params in [{'kind': 'speech'}, {'author': 'root'}, {'m': '13'}, {'m': '9-14'},
                       {'phase': 'ph3'}, {'kind': 'draft', 'author': 'root', 'm': '9-14', 'phase': 'ph3'}]:
            actual = client.get('/api/documents', params=params)
            assert actual.status_code == 200 and actual.json()
            for record in actual.json():
                assert not params.get('kind') or record['kind'] == params['kind']
                assert not params.get('author') or params['author'] in record['authors']
                assert not params.get('phase') or record['phase'] == params['phase']
                if 'm' in params:
                    bounds = [int(n) for n in params['m'].split('-')]
                    assert bounds[0] <= record['meeting'] <= bounds[-1]
        assert client.get('/api/documents/m01.a1').json()['id'] == 'm1.a1'
        intervention = corpus['summary']['intervention_ids'][0]
        assert client.get(f'/api/documents/{intervention}').json()['id'] == intervention
        assert client.get('/api/documents/absent').status_code == 404
        assert client.get('/api/documents', params={'author': "root' OR 1=1--"}).json() == []
        assert client.get('/api/documents', params={'kind': 'absent'}).json() == []
        assert len(client.get('/api/documents?kind=&author=&m=&phase=').json()) == len(corpus['records'])
        for value in ['abc', '0', '36', '15-1', '1-36', "1' OR 1=1--"]:
            assert client.get('/api/documents', params={'m': value}).status_code == 422
        monkeypatch.setattr(paths, 'DB', corpus['root'] / 'missing.sqlite')
        assert client.get('/api/documents').status_code == 503
        assert not paths.DB.exists()
        monkeypatch.setattr(paths, 'DB', corpus['root'] / 'empty.sqlite')
        sqlite3.connect(paths.DB).close()
        assert client.get('/api/documents').status_code == 503


def test_rules_and_speech_cues():
    for fr, en, expected in [
        ('Discours prononcé par M. X', '', 'speech'), ('Contre-projet de M. X', '', 'proposal'),
        ('Remarques et amendements au projet', '', 'amendment'),
        ('Projet des Cinq Puissances neutres', '', 'reference_plan'),
        ('Mémoire concernant le projet des Cinq Puissances', '', 'memo'),
        ('', 'Draft scheme', 'draft'), ('', 'Letter from X to Y', 'letter'),
        ('Aperçu des questions', '', 'agenda'), ('Règles de procédure', '', 'rules'),
        ('Titre inconnu', '', 'other')]:
        assert stage.classify(fr, en) == expected
    assert stage.clean('# **Discours** [titre](https://example.org)') == 'Discours titre'
    for fr, en, expected in [
        ('Il prononce un discours.', '', True), ('', 'He delivered a speech.', True),
        ('Il donne lecture de son discours.', '', True),
        ("Il donne lecture de l'article 10.", '', False)]:
        assert stage.speech_cue({'fr_text': fr, 'en_text': en}) == expected


def test_view_filters_sort_languages_links_and_errors():
    script = r"""
import assert from 'node:assert/strict';
class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.attrs = {}; this.dataset = {}; this._text = '';
  }
  set textContent(v) { this._text = v; this.children = []; }
  get textContent() {
    // Text pieces join directly, as in the DOM; a space separates two elements (for readable matching).
    const sep = (c, i) => (i && c.tag !== '#text' && this.children[i - 1].tag !== '#text' ? ' ' : '');
    return this._text + this.children.map((c, i) => sep(c, i) + c.textContent).join('');
  }
  set innerHTML(v) { throw new Error('Unsafe HTML: ' + v); }
  append(...items) { this.children.push(...items.map(textNode)); }
  replaceChildren(...items) { this._text = ''; this.children = items.map(textNode); }
  contains(n) { return n === this || this.children.some(c => c.contains(n)); }
  setAttribute(k, v) { this.attrs[k] = v; }
  removeAttribute(k) { delete this.attrs[k]; }
  querySelectorAll() { return all(this).filter(n => n.tag === 'input' && n.type === 'number'); }
  click() { this.clicked = true; }
}
const all = n => [n, ...n.children.flatMap(all)];
const find = (root, tag, text) => all(root).find(n => n.tag === tag && n.textContent.startsWith(text));
const inputs = root => all(root).filter(n => n.tag === 'input');
const rows = root => all(root).find(n => n.tag === 'tbody')?.children || [];
// Like the DOM, append() accepts strings and turns them into text nodes.
const textNode = item => {
  if (typeof item !== 'string') return item;
  const node = new Node('#text'); node._text = item; return node;
};
globalThis.document = { createElement: tag => new Node(tag) };
globalThis.location = { href: 'http://localhost/?dl=both#/docs' };
globalThis.history = { replaceState: (_, __, url) => { globalThis.lastURL = url; } };
const { render } = await import('./src/pv1920/web/js/views/documents.js');
const { state } = await import('./src/pv1920/web/js/state.js');
const root = new Node('main');
const base = { date: '1920-06-16', authors: ['root'],
  author_details: [{ id: 'root', name: 'Elihu Root', roster: true }],
  printed_from: 2, printed_to: 4, pdf_from: 12, pdf_to: 14, lang: 'both', phase: 'ph1',
  phase_details: { label_fr: 'Ouverture', label_en: 'Opening' }, seg_id: 's0012.01' };
const records = [{ ...base, id: 'm1.a1', meeting: 1, kind: 'speech',
  title_fr: 'Discours français', title_en: 'English speech' },
  { ...base, id: 'm2.a1', meeting: 2, kind: 'draft',
    title_fr: '<script>Projet</script>', title_en: 'English draft' },
  { ...base, id: 'm2.t001', meeting: 2, kind: 'intervention',
    title_fr: 'Intervention française', title_en: 'English intervention' },
  { ...base, id: 'm3.a1', meeting: 3, kind: 'letter', title_fr: 'Lettre à X', title_en: '', lang: 'fr-only',
    authors: ['albert-thomas'],
    author_details: [{ id: 'albert-thomas', name: 'Albert Thomas', roster: false }] }];
Object.assign(state, { dl: 'both' });
await render(root, state, { documents: { list: async () => records } });
assert.equal(rows(root).length, 4);
assert(find(root, 'a', 'Discours français').href.endsWith('#/m/1/s0012.01'));
assert(find(root, 'a', 'Elihu Root').href.endsWith('#/who/root'));
assert(!find(root, 'a', 'Albert Thomas'));
assert(find(root, 'a', '<script>Projet</script>'));
assert(find(root, 'td', '2–4 · PDF 12–14'));
find(root, 'button', 'Speeches').onclick();
assert.equal(rows(root).length, 2);
find(root, 'button', 'All documents').onclick();
find(root, 'button', 'Letter (').onclick();
assert.equal(rows(root).length, 1);
find(root, 'button', 'Clear filters').onclick();
find(root, 'button', 'Elihu Root (').onclick();
assert.equal(rows(root).length, 3);
assert(lastURL.includes('docs_author=root'));
find(root, 'button', 'Clear filters').onclick();
inputs(root)[0].value = 'francais'; inputs(root)[0].oninput();
assert.equal(rows(root).length, 2);
find(root, 'button', 'Clear filters').onclick();
inputs(root)[1].value = '3'; inputs(root)[1].oninput();
assert.equal(rows(root).length, 1);
find(root, 'button', 'Clear filters').onclick();
find(root, 'button', 'FR only (').onclick();
assert.equal(rows(root).length, 1);
find(root, 'button', 'Clear filters').onclick();
find(root, 'button', 'Meeting').onclick();
assert.equal(rows(root)[0].children[0].textContent, '3');
const row = rows(root)[0];
row.onclick({ target: { closest: () => null }, button: 0 });
assert(row.children[3].children[0].children[0].clicked);
for (const key of Object.keys(state)) delete state[key];
state.dl = 'en';
await render(root, state, { documents: async () => records });
assert(find(root, 'a', 'English speech'));
assert(!find(root, 'a', 'Discours français'));
assert(find(root, 'a', 'Translation unavailable'));
for (const key of Object.keys(state)) delete state[key];
state.dl = 'fr';
await render(root, state, { documents: async () => records });
assert(find(root, 'button', 'Discours'));
assert(find(root, 'a', 'Discours français'));
assert(!find(root, 'a', 'English speech'));
await render(root, state, { documents: async () => [] });
assert(root.textContent.includes('Aucun document'));
await render(root, state, { documents: async () => { throw new Error('Build unavailable'); } });
assert(root.textContent.includes('Build unavailable'));
let release;
const pending = render(root, state, { documents: () => new Promise(resolve => { release = resolve; }) });
root.replaceChildren(new Node('p'));
release(records); await pending;
assert(!root.textContent.includes('Discours'));
globalThis.fetch = async () => ({
  ok: false, status: 503, json: async () => ({ detail: 'Run documents stage' })
});
await render(root, state, {});
assert(root.textContent.includes('Run documents stage'));
"""
    result = subprocess.run(['node', '--input-type=module', '-e', script], cwd=paths.ROOT,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
