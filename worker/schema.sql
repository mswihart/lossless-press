-- One row per reader per story. reader is a keyed hash of the IP, never the IP itself.
CREATE TABLE IF NOT EXISTS votes (
  reader TEXT NOT NULL,
  story  TEXT NOT NULL,
  v      INTEGER NOT NULL,  -- 1 signal, -1 noise
  t      INTEGER NOT NULL,  -- ms since epoch
  PRIMARY KEY (reader, story)
);
CREATE INDEX IF NOT EXISTS votes_t ON votes(t);
-- The publisher's answers to story pairs (pairs.py). The Worker creates this one itself.
CREATE TABLE IF NOT EXISTS choices (
  id   TEXT PRIMARY KEY,   -- the pair
  pick TEXT NOT NULL,      -- a, b or same
  why  TEXT NOT NULL,
  pair TEXT NOT NULL,      -- both stories as they were shown, with the editor's scores, as JSON
  t    INTEGER NOT NULL
);
