CREATE TABLE IF NOT EXISTS document (
    id TEXT PRIMARY KEY, annex_id TEXT REFERENCES annex(id), turn_id TEXT REFERENCES turn(id),
    meeting INTEGER NOT NULL REFERENCES meeting(n), date TEXT NOT NULL,
    pdf_from INTEGER NOT NULL REFERENCES page(pdf), pdf_to INTEGER NOT NULL REFERENCES page(pdf),
    printed_from INTEGER, printed_to INTEGER, title_fr TEXT NOT NULL, title_en TEXT NOT NULL,
    kind TEXT NOT NULL, delivered_by TEXT, stage TEXT, text_id TEXT,
    lang TEXT NOT NULL CHECK (lang IN ('both', 'fr-only')),
    seg_id TEXT NOT NULL REFERENCES segment(id), phase TEXT, data TEXT NOT NULL
);
-- Authors may be external persons or institutional authors absent from the speakers roster.
CREATE TABLE IF NOT EXISTS document_author (
    document_id TEXT NOT NULL REFERENCES document(id), author_id TEXT NOT NULL,
    name TEXT NOT NULL, roster INTEGER NOT NULL CHECK (roster IN (0, 1)), ord INTEGER NOT NULL,
    PRIMARY KEY (document_id, author_id)
);
CREATE INDEX IF NOT EXISTS documents_kind_meeting ON document(kind, meeting);
CREATE INDEX IF NOT EXISTS documents_phase ON document(phase);
CREATE INDEX IF NOT EXISTS documents_author ON document_author(author_id, document_id);
