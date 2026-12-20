CREATE TABLE IF NOT EXISTS person (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, forms_fr TEXT NOT NULL, forms_en TEXT NOT NULL,
    state TEXT, seat TEXT, role TEXT NOT NULL, orig_lang TEXT NOT NULL,
    cue_keys TEXT NOT NULL, note TEXT, present_from INTEGER, present_to INTEGER
);
CREATE TABLE IF NOT EXISTS presence (
    meeting INTEGER NOT NULL REFERENCES meeting(n), person_id TEXT NOT NULL REFERENCES person(id),
    kind TEXT NOT NULL CHECK (kind IN ('present', 'other', 'partial')), note TEXT,
    PRIMARY KEY (meeting, person_id)
);
CREATE TABLE IF NOT EXISTS turn (
    id TEXT PRIMARY KEY, meeting INTEGER NOT NULL REFERENCES meeting(n), n INTEGER NOT NULL,
    speaker_id TEXT REFERENCES person(id), capacity TEXT, conf TEXT NOT NULL,
    orig_lang TEXT, cue_fr TEXT, cue_en TEXT, flags TEXT NOT NULL,
    words_fr INTEGER NOT NULL, words_en INTEGER NOT NULL, UNIQUE (meeting, n)
);
CREATE TABLE IF NOT EXISTS turn_segment (
    turn_id TEXT NOT NULL REFERENCES turn(id), seg_id TEXT NOT NULL UNIQUE REFERENCES segment(id),
    ord INTEGER NOT NULL, PRIMARY KEY (turn_id, ord)
);
CREATE INDEX IF NOT EXISTS speakers_turn_person ON turn(speaker_id, meeting);
CREATE INDEX IF NOT EXISTS speakers_presence_person ON presence(person_id, meeting);
