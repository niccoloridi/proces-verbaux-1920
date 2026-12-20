import { api } from './api.js';
import './context.js';
import { link, navigate, readState, state } from './state.js';
import { cancelChrono, chrono, element, rail } from './views/chrono.js';
import { render as topicsV1 } from './views/topics_v1.js';
import { render as members } from './views/members.js';
import { render as provisions } from './views/provisions.js';
import { render as search } from './views/search.js';
import { render as documents } from './views/documents.js';
import { render as about } from './views/about.js';

let meetings;
let currentPath = '/m/1';
let renderVersion = 0;
const future = { coal: 'Unavailable in this edition' };
const panel = document.querySelector('#facsimile');
const image = document.querySelector('#page-image');
const imageStatus = document.querySelector('#image-status');
const boxes = document.querySelector('#facs-boxes');
const facsToggle = document.querySelector('#facs-toggle');
let facsPdf = null;
let follow = true;  // always follows the text; ‹ › page browsing pauses it until the text is scrolled again

function applyLanguage() {
  document.body.dataset.dl = state.dl;
  for (const button of document.querySelectorAll('button[data-dl]')) {
    button.setAttribute('aria-pressed', String(button.dataset.dl === state.dl));
  }
}
async function render() {
  const version = ++renderVersion;
  currentPath = readState();
  history.replaceState(null, '', link(currentPath));
  applyLanguage();
  const [, view, selected = '1', segment] = currentPath.split('/');
  document.body.dataset.view = view;
  for (const tab of document.querySelectorAll('#tabs a')) {
    const route = tab.dataset.view === 'm' ? `/m/${view === 'm' ? selected : '1'}` : `/${tab.dataset.view}`;
    tab.dataset.route = route;
    tab.href = link(route);
    if (tab.dataset.view === view) tab.setAttribute('aria-current', 'page');
    else tab.removeAttribute('aria-current');
  }
  try {
    meetings ||= await api.meetings();
    if (version !== renderVersion) return;
    rail(meetings, view === 'm' ? selected : null);
    if (view === 'm') {
      await chrono(meetings, selected, segment);
      if (state.facs === '1' && panel.hidden) openFacsimile();
      window.dispatchEvent(new Event('pv:rendered'));
    }
    else if (view === 'topic') {
      cancelChrono();
      await topicsV1(document.querySelector('#reader'), state, api);
    } else if (view === 'about') {
      cancelChrono();
      await about(document.querySelector('#reader'), state, api);
    } else if (view === 'docs') {
      cancelChrono();
      await documents(document.querySelector('#reader'), state, api);
    } else if (view === 'search') {
      cancelChrono();
      await search(document.querySelector('#reader'), state, api);
    } else if (view === 'prov') {
      cancelChrono();
      await provisions(document.querySelector('#reader'), state, api);
    } else if (view === 'who') {
      cancelChrono();
      await members(document.querySelector('#reader'), state, api);
    } else {
      cancelChrono();
      const main = document.querySelector('#reader');
      main.removeAttribute('aria-busy');
      main.replaceChildren(element('h2', document.querySelector('#tabs [aria-current]')?.textContent || 'View'),
        element('p', future[view] ? `This view arrives in ${future[view]}.` : 'View not found.'));
    }
  } catch (error) {
    document.querySelector('#reader').replaceChildren(element('p', error.message, 'status'));
  }
}
document.addEventListener('click', event => {
  const route = event.target.closest('a[data-route]');
  if (route && !event.ctrlKey && !event.metaKey && !event.shiftKey && event.button === 0) {
    event.preventDefault();
    navigate(route.dataset.route);
    return;
  }
  const anchor = event.target.closest('a.nref, a[data-anchor]');
  if (anchor) {
    event.preventDefault();
    const target = document.getElementById(anchor.dataset.anchor || anchor.getAttribute('href').slice(1));
    if (target) {
      target.tabIndex = -1;
      target.scrollIntoView({ block: 'center' });
      target.focus({ preventScroll: true });
      document.querySelectorAll('.note-highlight').forEach(node => node.classList.remove('note-highlight'));
      target.classList.add('note-highlight');
    }
  }
  const page = event.target.closest('button[data-pdf]');
  if (page) openFacsimile(Number(page.dataset.pdf), true);
  const language = event.target.closest('button[data-dl]');
  if (language) navigate(currentPath, { dl: language.dataset.dl }, true);
});
image.onload = () => { imageStatus.textContent = ''; drawCurrentBoxes(); };
image.onerror = () => { imageStatus.textContent = 'The facsimile could not be loaded.'; };

// Facsimile: a docked panel beside the text (no modal, no dimming), following the passage being read.
function persistFacs(open) { try { localStorage.setItem('pv-facs', open ? '1' : '0'); } catch { /* optional */ } }
function setFacsPage(pdf) {
  if (!pdf || pdf === facsPdf) return;
  facsPdf = pdf;
  document.querySelector('#facsimile-title').textContent = `Facsimile · PDF ${pdf}`;
  imageStatus.textContent = 'Loading facsimile…';
  image.alt = `Original printed page, PDF ${pdf}`;
  image.src = `/api/pages/${pdf}.jpg`;
  boxes.replaceChildren();
}
function openFacsimile(pdf, explicit = false) {
  panel.hidden = false;
  document.body.classList.add('facs-open');
  facsToggle.setAttribute('aria-pressed', 'true');
  persistFacs(true);
  setFacsPage(pdf || currentRow()?.dataset.pdf && Number(currentRow().dataset.pdf));
  drawCurrentBoxes();
}
function closeFacsimile() {
  panel.hidden = true;
  for (const el of document.querySelectorAll('#reader article.segment.reading')) el.classList.remove('reading');
  document.body.classList.remove('facs-open');
  facsToggle.setAttribute('aria-pressed', 'false');
  persistFacs(false);
}
// The reading line: a quarter of the way down the visible text, where the eye is, not under the header.
function readingLine() {
  const head = document.querySelector('header').getBoundingClientRect().bottom;
  return head + Math.max(8, (window.innerHeight - head) * 0.25);
}
function currentRow() {
  const top = readingLine();
  for (const row of document.querySelectorAll('#reader article.segment')) {
    const r = row.getBoundingClientRect();
    if (r.bottom > top) return row;
  }
  return null;
}
// Boxes of a segment on one facsimile page. A paragraph rejoined across a page turn has one box per page
// ([{pdf, bbox}, …]); only the part on the page shown is drawn.
function rectsOf(row, pdf = facsPdf) {
  let b;
  try { b = JSON.parse(row.dataset.bbox || '{}'); } catch { return []; }
  const out = [];
  for (const key of ['fr', 'en', 'full']) {
    const v = b[key];
    if (!Array.isArray(v) || !v.length) continue;
    if (typeof v[0] === 'object' && !Array.isArray(v[0])) {
      for (const part of v) if (part && Number(part.pdf) === Number(pdf) && part.bbox?.length === 4) out.push(part.bbox);
    } else if (Array.isArray(v[0])) {
      if (v[0].length === 4) out.push(v[0]);
    } else if (v.length === 4) out.push(v);
  }
  return out;
}
function drawCurrentBoxes() {
  if (panel.hidden) return;
  boxes.replaceChildren();
  const row = currentRow();
  const rows = [...document.querySelectorAll(`#reader article.segment[data-pdfs~="${facsPdf}"]`)];
  const ns = 'http://www.w3.org/2000/svg';
  for (const r of rows) {
    for (const [x0, y0, x1, y1] of rectsOf(r)) {
      const rect = document.createElementNS(ns, 'rect');
      rect.setAttribute('x', x0); rect.setAttribute('y', y0);
      rect.setAttribute('width', x1 - x0); rect.setAttribute('height', y1 - y0);
      rect.setAttribute('class', r === row ? 'cur' : '');
      rect.dataset.seg = r.id;
      boxes.append(rect);
    }
  }
  for (const el of document.querySelectorAll('#reader article.segment.reading')) if (el !== row) el.classList.remove('reading');
  if (row) row.classList.add('reading');
  if (follow && row && rows.includes(row)) followScan(row);
}
// Keep the passage being read in view on the scan: scroll the panel to the matching height on the page,
// interpolating through the segment so the page moves continuously with the text.
function followScan(row) {
  const rects = rectsOf(row);
  const frame = image.parentElement;
  if (!rects.length || !image.complete || !frame.offsetHeight) return;
  const y0 = Math.min(...rects.map(r => r[1])), y1 = Math.max(...rects.map(r => r[3]));
  const top = readingLine();
  const r = row.getBoundingClientRect();
  const progress = Math.min(1, Math.max(0, (top - r.top) / (r.height || 1)));
  const y = (y0 + progress * (y1 - y0)) * frame.offsetHeight;
  const frameTop = frame.getBoundingClientRect().top - panel.getBoundingClientRect().top + panel.scrollTop;
  panel.scrollTop = Math.max(0, frameTop + y - panel.clientHeight * 0.35);
}
let ticking = false;
window.addEventListener('scroll', () => {
  if (ticking || panel.hidden) return;
  ticking = true;
  requestAnimationFrame(() => {
    ticking = false;
    const row = currentRow();
    if (!row) return;
    follow = true;
    setFacsPage(Number(row.dataset.pdf));
    drawCurrentBoxes();
  });
}, { passive: true });
boxes.addEventListener('click', event => {
  const target = event.target.closest('rect');
  if (!target) return;
  const row = document.getElementById(target.dataset.seg);
  if (row) {
    row.scrollIntoView({ block: 'start', behavior: 'smooth' });
    row.classList.add('highlight');
    setTimeout(() => row.classList.remove('highlight'), 1600);
  }
});
facsToggle.onclick = () => (panel.hidden ? openFacsimile() : closeFacsimile());
document.querySelector('#facs-prev').onclick = () => { follow = false; setFacsPage(Math.max(1, (facsPdf || 2) - 1)); drawCurrentBoxes(); };
document.querySelector('#facs-next').onclick = () => { follow = false; setFacsPage((facsPdf || 0) + 1); drawCurrentBoxes(); };
document.querySelector('#close-facsimile').onclick = closeFacsimile;
window.addEventListener('pv:rendered', () => { if (!panel.hidden) { facsPdf = null; const row = currentRow(); setFacsPage(row ? Number(row.dataset.pdf) : null); drawCurrentBoxes(); } });
try {
  const theme = localStorage.getItem('pv-theme');
  if (theme) document.documentElement.dataset.theme = theme;
} catch { /* Storage can be disabled. */ }
document.querySelector('#theme').onclick = () => {
  const root = document.documentElement;
  const theme = root.dataset.theme || (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
  root.dataset.theme = theme === 'dark' ? 'light' : 'dark';
  try { localStorage.setItem('pv-theme', root.dataset.theme); } catch { /* Optional persistence. */ }
};
try { if (localStorage.getItem('pv-facs') === '1') { panel.hidden = false; document.body.classList.add('facs-open'); facsToggle.setAttribute('aria-pressed', 'true'); } } catch { /* optional */ }
// Advisory on the state of the text: shown until dismissed for the session.
(() => {
  const box = document.querySelector('#advisory');
  if (!box) return;
  let dismissed = false;
  try { dismissed = sessionStorage.getItem('pv-advisory') === '1'; } catch { /* optional */ }
  box.hidden = dismissed;
  document.querySelector('#advisory-close').onclick = () => {
    box.hidden = true;
    try { sessionStorage.setItem('pv-advisory', '1'); } catch { /* optional */ }
  };
})();
window.addEventListener('hashchange', render);
window.addEventListener('popstate', render);
window.addEventListener('pv:navigate', render);
render();
