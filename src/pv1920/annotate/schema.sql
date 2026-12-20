CREATE TABLE IF NOT EXISTS annotation_row (
    id INTEGER PRIMARY KEY,
    task TEXT NOT NULL,
    scope TEXT NOT NULL,
    pass_number INTEGER NOT NULL,
    seg_id TEXT NOT NULL REFERENCES segment(id),
    lang TEXT NOT NULL,
    start INTEGER NOT NULL,
    end INTEGER NOT NULL,
    quote TEXT NOT NULL,
    row_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS annotation_row_segment ON annotation_row(seg_id);
CREATE INDEX IF NOT EXISTS annotation_row_task ON annotation_row(task, scope, pass_number);
