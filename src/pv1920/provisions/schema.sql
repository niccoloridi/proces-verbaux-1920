PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS provision_text (
    id TEXT PRIMARY KEY, stage TEXT NOT NULL, ord INTEGER NOT NULL, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provision_version (
    id TEXT PRIMARY KEY, text_id TEXT NOT NULL REFERENCES provision_text(id),
    stage TEXT NOT NULL, chapter TEXT NOT NULL, num TEXT NOT NULL, num_sort INTEGER NOT NULL,
    ord INTEGER NOT NULL, fr TEXT NOT NULL CHECK(length(fr) > 0), en TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS provision_version_text ON provision_version(text_id, ord);
CREATE TABLE IF NOT EXISTS provision_para (
    id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES provision_version(id),
    n INTEGER NOT NULL, fr TEXT NOT NULL, en TEXT NOT NULL, seg_id TEXT, data TEXT NOT NULL,
    UNIQUE(version_id, n)
);
CREATE TABLE IF NOT EXISTS provision_cue (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('renumber','derived_from','merge','split','new')),
    seg_id TEXT NOT NULL, lang TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL,
    quote TEXT NOT NULL, data TEXT NOT NULL
);
