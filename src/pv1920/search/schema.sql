CREATE TABLE IF NOT EXISTS search_text (
    id TEXT PRIMARY KEY REFERENCES segment(id), fr_text TEXT NOT NULL, en_text TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS seg_fts_fr USING fts5(
    fr_text, content='search_text', content_rowid='rowid', tokenize='unicode61 remove_diacritics 2'
);
CREATE VIRTUAL TABLE IF NOT EXISTS seg_fts_en USING fts5(
    en_text, content='search_text', content_rowid='rowid', tokenize='porter unicode61'
);
