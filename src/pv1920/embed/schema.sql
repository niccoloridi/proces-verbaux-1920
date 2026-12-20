CREATE TABLE IF NOT EXISTS embed_model (
    model TEXT PRIMARY KEY, directory TEXT NOT NULL, vectors INTEGER NOT NULL,
    dimensions INTEGER NOT NULL, built_utc TEXT NOT NULL
);
