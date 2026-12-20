"""Exercise the public view with injected APIs and a deliberately HTML-hostile DOM."""

import subprocess

from pv1920 import paths


def test_statute_landing_filters_ladder_language_and_errors():
    script = r"""
import assert from 'node:assert/strict';
class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.attrs = {}; this.dataset = {}; this._text = '';
  }
  set textContent(value) { this._text = String(value); this.children = []; }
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
globalThis.location = { href: 'http://localhost/?dl=both#/prov', hash: '#/prov' };
const { render } = await import('./src/pv1920/web/js/views/provisions.js');
const { state } = await import('./src/pv1920/web/js/state.js');
state.dl = 'both';
const all = node => [node, ...node.children.flatMap(all)];
const find = (root, tag, text) => all(root).find(n => n.tag === tag && n.textContent.includes(text));
const articles = [{ num: '38', chapter: '2', chapter_title_fr: 'Compétence', chapter_title_en: 'Jurisdiction',
  lineage_id: 'L38', status: 'survived', label_fr: '<script>FR label</script>',
  label_en: 'EN label', flags: [],
  ladder: [{ id: 'S5.a38', stage: 'S5', text_id: 'S5', num: '38' },
    { id: 'S4.a35', stage: 'S4', text_id: 'S4', num: '35' }] },
  { num: '26', lineage_id: 'L26', chapter: '1', status: 'added_after_committee', label_fr: 'Added',
    label_en: 'Added', ladder: [] }];
const dropped = [{ id: 'LX-1', status: 'dropped_in_committee', label_fr: 'Dropped',
  label_en: 'Dropped', ladder: [] },
  { id: 'LX-2', status: 'dropped_by_assembly', label_fr: 'Omitted', label_en: 'Omitted', ladder: [] }];
const edge = { from_ver: 'S4.a35', to_ver: 'S5.a38', relation: 'revised', score: .7,
  status: 'auto', cue_id: 'cue.test' };
const detail = { id: 'L38', status: 'survived', edges: [edge],
  ladder: [{ id: 'S5.a38', stage: 'S5', text_id: 'S5', num: '38', fr: 'FR newer', en: 'EN newer',
    diffs: [], debates: [], paras: [] },
    { id: 'S4.a35', stage: 'S4', text_id: 'S4', num: '35', fr: 'FR older', en: 'EN older', meeting: 32,
      paras: [{seg_id: 's0690.04'}],
      diffs: [{ to_ver: 'S5.a38', edge, cue: { evidence: { quote: '<img onerror=attack>' } },
        ops: { fr: [{op: 'delete', text: 'ancien'}, {op: 'insert', text: 'nouveau'}],
          en: [{op: 'delete', text: 'old'}, {op: 'insert', text: 'new'}] } }],
      debates: [{ seg_id: 's0690.04', meeting: 32, matches: [{lang:'fr',quote:'article 35 français'},
        {lang:'en',quote:'article 35 English'}] }] }],
  ledger: [{ article: '35', outcome: 'adopted', quote: 'Ledger source', evidence: {seg_id: 's0659.01'} }] };
const api = { provisions: { statute: async () => articles, lineages: async () => dropped,
  lineage: async id => { assert.equal(id, 'L38'); return detail; },
  texts: async () => [], cues: async () => [] } };
const root = new Node('main');
await render(root, state, api);
assert(find(root, 'a', 'Art. 38').href.endsWith('#/prov/L38'));
assert(find(root, 'p', '<script>FR label</script>'));
assert(find(root, 'span', '35'));
assert(!find(root, 'a', 'LX-1'));
const toggles = all(root).filter(n => n.tag === 'input');
toggles[0].checked = true; toggles[0].change();
assert(find(root, 'a', 'LX-1'));
toggles[1].checked = true; toggles[1].change();
assert(find(root, 'a', 'LX-2'));
toggles[2].checked = true; toggles[2].change();
assert(!find(root, 'a', 'Art. 38'));
assert(find(root, 'a', 'Art. 26'));
location.hash = '#/prov/L38';
await render(root, state, api);
assert(find(root, 'summary', 'S5 · S5 · Art. 38'));
assert(find(root, 'summary', 'S4 · S4 · Art. 35'));
assert(find(root, 'ins', 'nouveau') && find(root, 'del', 'ancien'));
assert(find(root, 'ins', 'new') && find(root, 'del', 'old'));
assert(find(root, 'blockquote', '<img onerror=attack>'));
assert(find(root, 'a', 's0690.04').href.endsWith('#/m/32/s0690.04'));
assert(find(root, 'a', 's0659.01').href.endsWith('#/m/31/s0659.01'));
state.dl = 'en';
await render(root, state, api);
assert(find(root, 'p', 'EN older') && !find(root, 'p', 'FR older'));
assert(find(root, 'ins', 'new') && !find(root, 'ins', 'nouveau'));
assert(!find(root, 'blockquote', 'article 35 français'));
await render(root, state, {provisions: {lineage: async () => {throw new Error('Unavailable lineage');}}});
assert(root.textContent.includes('Unavailable lineage'));
"""
    result = subprocess.run(["node", "--input-type=module", "-e", script], cwd=paths.ROOT,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
