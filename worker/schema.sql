-- One row per reader per story. reader is a keyed hash of the IP, never the IP itself.
CREATE TABLE IF NOT EXISTS votes (
  reader TEXT NOT NULL,
  story  TEXT NOT NULL,
  v      INTEGER NOT NULL,  -- 1 signal, -1 noise
  t      INTEGER NOT NULL,  -- ms since epoch
  PRIMARY KEY (reader, story)
);
CREATE INDEX IF NOT EXISTS votes_t ON votes(t);
