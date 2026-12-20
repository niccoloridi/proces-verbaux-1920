CREATE TABLE IF NOT EXISTS concept (id TEXT PRIMARY KEY, type TEXT NOT NULL, pref_fr TEXT, pref_en TEXT,
    alt_fr TEXT NOT NULL, alt_en TEXT NOT NULL, scope_note_en TEXT, status TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS concept_broader (child TEXT REFERENCES concept(id), parent TEXT REFERENCES concept(id),
    PRIMARY KEY(child,parent), CHECK(child != parent));
CREATE TABLE IF NOT EXISTS concept_related (child TEXT REFERENCES concept(id), related TEXT REFERENCES concept(id),
    PRIMARY KEY(child,related));
CREATE TABLE IF NOT EXISTS concept_printed (concept TEXT REFERENCES concept(id), node_id TEXT, data TEXT NOT NULL,
    PRIMARY KEY(concept,node_id));
CREATE TABLE IF NOT EXISTS posting (concept TEXT REFERENCES concept(id), seg_id TEXT REFERENCES segment(id),
    source TEXT NOT NULL CHECK(source IN ('printed','rule','llm')), weight REAL NOT NULL, evidence TEXT NOT NULL,
    PRIMARY KEY(concept,seg_id,source,evidence));
CREATE INDEX IF NOT EXISTS thesaurus_posting_segment ON posting(seg_id);
CREATE INDEX IF NOT EXISTS thesaurus_broader_parent ON concept_broader(parent);
CREATE VIRTUAL TABLE IF NOT EXISTS concept_fts USING fts5(id UNINDEXED, pref_fr, pref_en, alt_fr, alt_en,
    scope_note_en, tokenize='unicode61 remove_diacritics 2');
