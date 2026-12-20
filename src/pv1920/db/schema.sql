PRAGMA foreign_keys = ON;
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE meeting (
    n INTEGER PRIMARY KEY, date TEXT NOT NULL, public INTEGER NOT NULL,
    pdf_start INTEGER NOT NULL, pdf_end INTEGER NOT NULL, title_fr TEXT, title_en TEXT
);
CREATE TABLE page (pdf INTEGER PRIMARY KEY, printed INTEGER, folio TEXT, layout TEXT NOT NULL,
                   meeting INTEGER REFERENCES meeting(n));
CREATE TABLE segment (
    id TEXT PRIMARY KEY, meeting INTEGER REFERENCES meeting(n), doc TEXT NOT NULL,
    annex_id TEXT REFERENCES annex(id) DEFERRABLE INITIALLY DEFERRED,
    pdf_from INTEGER REFERENCES page(pdf), pdf_to INTEGER REFERENCES page(pdf),
    printed_from INTEGER, ord INTEGER UNIQUE NOT NULL, layout TEXT, kind TEXT, row_type TEXT,
    fr_md TEXT, en_md TEXT, full_md TEXT, fr_html TEXT, en_html TEXT, full_html TEXT,
    fr_text TEXT, en_text TEXT, full_text TEXT, bbox_fr TEXT, bbox_en TEXT, bbox_full TEXT,
    notes TEXT NOT NULL, merged_ids TEXT NOT NULL, page_markers TEXT NOT NULL,
    text_sha TEXT NOT NULL, lang TEXT NOT NULL CHECK (lang IN ('fr','en','both','und')),
    section TEXT NOT NULL, ord_in_meeting INTEGER NOT NULL CHECK (ord_in_meeting > 0),
    text_id TEXT, parts TEXT NOT NULL, align_flag TEXT CHECK (align_flag IS NULL OR align_flag='one_sided')
);
CREATE INDEX segment_meeting ON segment(meeting);
CREATE INDEX segment_pdf_from ON segment(pdf_from);
CREATE INDEX segment_section_ord ON segment(section, ord_in_meeting);
CREATE INDEX segment_annex ON segment(annex_id);
CREATE INDEX segment_text ON segment(text_id);
CREATE TABLE segment_alias (
    old_id TEXT PRIMARY KEY, new_id TEXT NOT NULL REFERENCES segment(id),
    reason TEXT NOT NULL, since_version TEXT NOT NULL
);
CREATE TABLE annex (
    id TEXT PRIMARY KEY, meeting INTEGER NOT NULL REFERENCES meeting(n), number TEXT NOT NULL,
    pdf INTEGER NOT NULL REFERENCES page(pdf), pdf_to INTEGER NOT NULL REFERENCES page(pdf),
    label_fr TEXT, label_en TEXT,
    seg_id TEXT NOT NULL REFERENCES segment(id)
);
CREATE TABLE note (
    id TEXT PRIMARY KEY, page_pdf INTEGER NOT NULL REFERENCES page(pdf),
    seg_id TEXT NOT NULL REFERENCES segment(id), col TEXT NOT NULL, n TEXT NOT NULL,
    html TEXT NOT NULL, text TEXT NOT NULL
);
