"""Build the documents registry after the segment build and speakers, without changing source IDs.

``authors`` contains roster IDs or explicit external/institutional IDs;
``author_details`` supplies display names and whether a Members link exists.
``delivered_by`` is a single speaker ID, or null when unknown/not a speech.
Optional documents.yaml accepts ``documents: [{id: ..., field: ...}]`` or an ID
mapping. Overrides replace fields last; padded annex IDs are accepted as aliases.
"""

import hashlib
import html
import json
import re
import sqlite3
import time
import unicodedata
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

import yaml

from pv1920 import paths

OUTPUT = paths.ROOT / 'data/build/documents'
TEXTS = paths.ROOT / 'data/curated/texts.yaml'
ROSTER = paths.ROOT / 'data/curated/roster.yaml'
PHASES = paths.ROOT / 'data/curated/phases.yaml'
OVERRIDES = paths.ROOT / 'data/curated/documents.yaml'
SEGMENTS = paths.ROOT / 'data/build/segments/segments.jsonl'
SCHEMA = Path(__file__).with_name('schema.sql')
KINDS = {'speech', 'intervention', 'draft', 'proposal', 'amendment', 'memo', 'letter',
         'resolution', 'agenda', 'report', 'rules', 'reference_plan', 'reference', 'other'}
AUTHOR_NAMES = {'albert-thomas': 'Albert Thomas', 'five_neutral_powers': 'Five Neutral Powers',
                'drafting_committee': 'Drafting committee', 'committee': 'The Committee'}


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def folded(text):
    text = unicodedata.normalize('NFKD', text or '')
    plain = ''.join(c for c in text.lower() if not unicodedata.combining(c))
    return re.sub(r'[^a-z0-9]+', ' ', plain).strip()


def clean(text):
    text = html.unescape(text or '')
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text)
    text = re.sub(r'\$\^\{[^}]*\}\$|\$[^$]*\$|[*#_`]', '', text)
    return ' '.join(text.split())


def annex_alias(identifier):
    return re.sub(r'^m0+(\d+)\.', r'm\1.', identifier)


def classify(fr, en):
    title = folded(fr + ' ' + en)
    # Specific compound forms precede generic words like "projet" and "plan".
    rules = [
        ('reference_plan', r'^(?:projet des cinq puissances|.*five (?:neutral )?powers.*(?:plan|scheme))'),
        ('memo', r'\b(?:tableau synoptique|synopsis)\b'),
        ('speech', r'\b(?:discours|speech|allocution|expose|address)\b'),
        ('amendment', r'^(?:remarques et amendements|amendements?|amendments?)\b'),
        ('proposal', r'\bcontre projet\b'),
        ('rules', r'^(?:projet de )?regles de procedure\b|^rules of procedure\b'),
        ('agenda', r'\b(?:agenda|ordre du jour|apercu des questions)\b'),
        ('memo', r'^(?:note|notice|memoire|memorandum|annotations)\b'),
        ('letter', r'^(?:lettre|letter)\b'),
        ('draft', r'\b(?:projet|avant projet|draft|scheme|plan)\b'),
        ('proposal', r'\b(?:propositions?|proposals?)\b'),
        ('amendment', r'\b(?:amendements?|amendments?)\b'),
        ('memo', r'\b(?:note|notice|memoire|memorandum|annotations)\b'),
        ('letter', r'\b(?:lettre|letter)\b'),
        ('resolution', r'\b(?:resolution|voeu|vœu)\b'),
        ('report', r'\b(?:rapport|report)\b'),
    ]
    return next((kind for kind, pattern in rules if re.search(pattern, title)), 'other')


def source_text(segment, lang):
    value = segment.get(f'{lang}_text') or segment.get(f'{lang}_md') or ''
    if not value and segment.get('full_text'):
        full = segment['full_text']
        # The synopsis is printed as separate full-width French/English sections.
        full_lang = segment.get('lang')
        if folded(full).startswith('synopsis'):
            full_lang = 'en'
        elif full_lang not in ('fr', 'en'):
            full_lang = 'fr'
        if full_lang == lang:
            value = full
    return clean(value)


def titles(segments, lang):
    chosen = []
    for segment in segments:
        text = source_text(segment, lang)
        if not text or re.match(r'^annexe?\b', folded(text)):
            continue
        if not chosen:
            chosen.append(text)
            first_kind = segment['kind']
        elif first_kind == 'title' and (segment['kind'] == 'title' or text.startswith('(')) and not re.match(
                r'^(?:article|art|chapitre|chapter|titre|title|messieurs|gentlemen|[ivx]+ )\b', folded(text)):
            chosen.append(text)
        else:
            break
        if len(chosen) >= 3:
            break
    return ' · '.join(chosen)


def title_authors(fr, en, persons):
    """Prefer explicit by-clauses; avoid crediting authors of a cited rival plan."""
    found = []
    for title in (fr, en):
        normal = folded(re.sub(r'\((?:voir|see|compare|projet|plan|draft)[^)]*\)', '', title, flags=re.I))
        normal = re.sub(r'\b(?:texte communique par|text (?:communicated|submitted) by)\b.*?'
                        r'(?=\b(?:proposes par|proposed by)\b)', '', normal)
        clauses = re.findall(r'\b(?:par|by|from)\s+(.+?)(?=\b(?:au|aux|sur|concernant|'
                             r'concerning|to|en vue|avec|with)\b|$)', normal)
        if not clauses:
            primary = re.split(r'\b(?:au|aux|sur|concernant|concerning|to|en vue)\b', normal)[0]
            clauses = re.findall(
                r'\b(?:de|du|of)\s+((?:m |mr |lord |le |baron |sir |the president).+)', primary)
        for clause in clauses:
            matches = []
            for person in persons:
                positions = [m.start() for alias in person.get('cue_keys', [])
                             if (m := re.search(r'\b' + re.escape(folded(alias)) + r'\b', clause))]
                if positions:
                    matches.append((min(positions), person['id']))
            if re.search(r'\balbert thomas\b', clause):
                matches.append((clause.index('albert thomas'), 'albert-thomas'))
            for _, identifier in sorted(matches):
                if identifier not in found:
                    found.append(identifier)
    return found


def phase_for(meeting, phases):
    return next((p['id'] for p in phases if p['meetings'] and
                 p['meetings'][0] <= meeting <= p['meetings'][-1]), None)


def speech_cue(first):
    fr, en = folded(source_text(first, 'fr')), folded(source_text(first, 'en'))
    return bool(re.search(r'\bprononce un discours\b', fr) or
                re.search(r'\bdelivered a speech\b', en) or
                re.search(r'\bdonne lecture\b.{0,100}\b(?:discours|allocution)\b', fr))


def read_overrides(path):
    if not path.is_file():
        return {}
    value = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    value = value.get('documents', value)
    if isinstance(value, list):
        if len({v['id'] for v in value}) != len(value):
            raise ValueError('Duplicate document overrides')
        return {v['id']: {k: val for k, val in v.items() if k != 'id'} for v in value}
    return {key: val for key, val in value.items() if not key.startswith('_')}


def build(tables, texts, persons, phases, overrides):
    segments = {s['id']: s for s in tables['segment']}
    by_annex, by_turn = defaultdict(list), defaultdict(list)
    meetings = {m['n']: m for m in tables['meeting']}
    pages = {p['pdf']: p['printed'] for p in tables['page']}
    names = {p['id']: p['name'] for p in persons}
    for segment in tables['segment']:
        by_annex[segment['annex_id']].append(segment)
    for item in tables['turn_segment']:
        by_turn[item['turn_id']].append(segments[item['seg_id']])
    records = []

    def base(identifier, meeting, rows, seg_id):
        start, end = min(s['pdf_from'] for s in rows), max(s['pdf_to'] for s in rows)
        return {'id': identifier, 'meeting': meeting, 'date': meetings[meeting]['date'],
                'pdf_from': start, 'pdf_to': end, 'printed_from': pages[start], 'printed_to': pages[end],
                'seg_id': seg_id, 'phase': phase_for(meeting, phases),
                'phase_details': next((p for p in phases if p['id'] == phase_for(meeting, phases)), None),
                'lang': 'both' if any(source_text(s, 'en') for s in rows) else 'fr-only',
                'annex_id': None, 'turn_id': None, 'stage': None, 'text_id': None, 'delivered_by': None}

    for annex in tables['annex']:
        rows = by_annex[annex['id']]
        if not rows:
            raise ValueError(f"Annex {annex['id']} has no segments")
        record = base(annex['id'], annex['meeting'], rows, annex['seg_id'])
        record.update(annex_id=annex['id'], pdf_from=annex['pdf'], pdf_to=annex['pdf_to'],
                      printed_from=pages[annex['pdf']], printed_to=pages[annex['pdf_to']])
        fr, en = titles(rows, 'fr'), titles(rows, 'en')
        matches = [t for t in texts if t.get('src') == 'pv' and t['pdf'][0] <= annex['pdf_to']
                   and t['pdf'][1] >= annex['pdf'] and t.get('meeting') == annex['meeting']]
        # Prefer the greatest overlap; ranges in texts.yaml occasionally straddle an annex boundary.
        matches.sort(key=lambda t: -min(t['pdf'][1], annex['pdf_to']) + max(t['pdf'][0], annex['pdf']))
        authors = title_authors(fr, en, persons)
        if matches:
            record.update(stage=matches[0]['stage'], text_id=matches[0]['id'])
            if not authors:
                authors = list(matches[0].get('authors', []))
        kind = classify(fr, en)
        record.update(title_fr=fr, title_en=en, kind=kind, authors=authors)
        if kind == 'speech':
            record['delivered_by'] = next((a for a in authors if a in names), None)
        records.append(record)

    for turn in tables['turn']:
        rows = by_turn[turn['id']]
        # Only minutes: the annex copy already has its own document.
        if not rows or rows[0]['doc'] != 'minutes' or any(s['annex_id'] for s in rows):
            continue
        long = turn['words_fr'] >= 450 or (turn['speaker_id'] == 'root' and turn['words_en'] >= 450)
        cue = speech_cue(rows[0])
        if not (long or cue):
            continue
        person = turn['speaker_id']
        name = names.get(person, 'orateur non identifié')
        record = base(turn['id'], turn['meeting'], rows, rows[0]['id'])
        record.update(turn_id=turn['id'], kind='intervention', authors=[person] if person else [],
                      delivered_by=person, words_fr=turn['words_fr'], words_en=turn['words_en'],
                      selection='length+speech_cue' if long and cue else 'length' if long else 'speech_cue')
        for lang, prefix in [('fr', 'Intervention de'), ('en', 'Intervention by')]:
            excerpt = ' '.join(' '.join(source_text(s, lang) for s in rows).split()[:12])
            record[f'title_{lang}'] = f'{prefix} {name} — {excerpt}' if excerpt else ''
        records.append(record)

    by_id = {r['id']: r for r in records}
    for identifier, patch in overrides.items():
        identifier = identifier if identifier in by_id else annex_alias(identifier)
        if identifier not in by_id:
            raise ValueError(f'Override targets unknown document: {identifier}')
        if 'id' in patch and patch['id'] != identifier:
            raise ValueError('Overrides cannot rename documents')
        by_id[identifier].update(patch)
    for record in records:
        if record['kind'] not in KINDS or record['lang'] not in ('both', 'fr-only'):
            raise ValueError(f"Invalid kind/language: {record['id']}")
        seg = segments.get(record['seg_id'])
        if not seg or seg['meeting'] != record['meeting']:
            raise ValueError(f"Invalid source segment: {record['id']}")
        if not isinstance(record['authors'], list) or any(not isinstance(a, str) for a in record['authors']):
            raise ValueError(f"Invalid authors: {record['id']}")
        record['authors'] = list(dict.fromkeys(record['authors']))
        record['author_details'] = [
            {'id': a, 'name': names.get(a, AUTHOR_NAMES.get(a, a.replace('_', ' ').replace('-', ' '))),
             'roster': a in names} for a in record['authors']]
    return sorted(records, key=lambda r: (r['meeting'], r['pdf_from'], r['seg_id'], r['id']))


def run() -> dict:
    started = time.perf_counter()
    if not paths.DB.is_file() or not SEGMENTS.is_file():
        raise FileNotFoundError('Segment database and frozen segments required; run pv build first')
    persons = yaml.safe_load(ROSTER.read_text(encoding='utf-8'))['persons']
    texts = yaml.safe_load(TEXTS.read_text(encoding='utf-8'))['texts']
    phases = yaml.safe_load(PHASES.read_text(encoding='utf-8'))['phases']
    # YAML dates become date objects; export ISO strings, not Python objects.
    phases = json.loads(json.dumps(phases, default=str))
    with sqlite3.connect(paths.DB, timeout=60) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('BEGIN')
        tables = {}
        for table, order in [('annex', 'pdf, id'), ('meeting', 'n'), ('page', 'pdf'), ('segment', 'ord'),
                             ('turn', 'meeting, n'), ('turn_segment', 'turn_id, ord'), ('person', 'id')]:
            tables[table] = [dict(r) for r in connection.execute(f'SELECT * FROM {table} ORDER BY {order}')]
    records = build(tables, texts, persons, phases, read_overrides(OVERRIDES))
    counts = dict(sorted(Counter(r['kind'] for r in records).items()))
    summary = {'documents': len(records), 'annexes': sum(r['annex_id'] is not None for r in records),
               'interventions': sum(r['turn_id'] is not None for r in records), 'by_kind': counts,
               'unattributed': [r['id'] for r in records if not r['authors']],
               'intervention_ids': [r['id'] for r in records if r['turn_id']]}
    columns = ['id', 'annex_id', 'turn_id', 'meeting', 'date', 'pdf_from', 'pdf_to', 'printed_from',
               'printed_to', 'title_fr', 'title_en', 'kind', 'delivered_by', 'stage', 'text_id',
               'lang', 'seg_id', 'phase']
    with sqlite3.connect(paths.DB, timeout=60) as connection:
        connection.execute('PRAGMA foreign_keys=ON')
        connection.executescript(SCHEMA.read_text(encoding='utf-8'))
        # Later stages reference these rows: check foreign keys at COMMIT (the same ids are reloaded).
        connection.execute('BEGIN')
        connection.execute('PRAGMA defer_foreign_keys=ON')
        connection.execute('DELETE FROM document_author')
        connection.execute('DELETE FROM document')
        connection.executemany(f"INSERT INTO document ({','.join(columns)},data) VALUES "
                               f"({','.join('?' for _ in range(len(columns) + 1))})",
                               [(*(r[k] for k in columns), dumps(r)) for r in records])
        connection.executemany('INSERT INTO document_author VALUES (?,?,?,?,?)', [
            (r['id'], a['id'], a['name'], int(a['roster']), i)
            for r in records for i, a in enumerate(r['author_details'])])
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / 'documents.jsonl').write_text(''.join(dumps(r) + '\n' for r in records), encoding='utf-8')
    report = {**summary, 'intervention_list': [
        {k: r[k] for k in ('id', 'meeting', 'authors', 'words_fr', 'words_en', 'selection', 'seg_id')}
        for r in records if r['turn_id']],
        'unattributed_documents': [
            {k: r[k] for k in ('id', 'kind', 'title_fr', 'title_en', 'seg_id')}
            for r in records if not r['authors']]}
    (OUTPUT / 'report.json').write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + '\n', encoding='utf-8')
    inputs = [TEXTS, ROSTER, PHASES, SEGMENTS, SCHEMA, Path(__file__)]
    if OVERRIDES.is_file():
        inputs.append(OVERRIDES)
    provenance = {'stage': 'documents', 'build_utc': datetime.now(UTC).isoformat(),
                  'inputs': [{'path': str(p.relative_to(paths.ROOT)),
                              'sha256': hashlib.sha256(p.read_bytes()).hexdigest()} for p in inputs],
                  # Hash the actual read snapshot, not a mutable SQLite file containing our output.
                  'database_inputs': [{'table': table, 'rows': len(rows),
                                       'sha256': hashlib.sha256(dumps(rows).encode()).hexdigest()}
                                      for table, rows in tables.items()],
                  'counts': summary, 'elapsed_seconds': round(time.perf_counter() - started, 3)}
    (OUTPUT / 'prov.json').write_text(dumps(provenance) + '\n', encoding='utf-8')
    return summary


if __name__ == '__main__':
    print(dumps(run()))
