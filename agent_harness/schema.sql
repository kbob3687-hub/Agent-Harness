PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS releases(
  seq INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, manifest_sha TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS docs(
  id TEXT PRIMARY KEY, release_seq INTEGER NOT NULL REFERENCES releases,
  space TEXT NOT NULL, source_type TEXT NOT NULL, visibility TEXT NOT NULL,
  recorded_on TEXT NOT NULL, digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS readers(
  doc TEXT NOT NULL REFERENCES docs, actor TEXT NOT NULL, PRIMARY KEY(doc,actor)
);
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY, ref TEXT UNIQUE NOT NULL, doc TEXT NOT NULL REFERENCES docs,
  family TEXT NOT NULL, body TEXT NOT NULL, amount INTEGER, starts TEXT, replaces TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(tokens);
CREATE TABLE IF NOT EXISTS rule_windows(
  ref TEXT PRIMARY KEY REFERENCES chunks(ref), starts TEXT NOT NULL,
  ends TEXT, replaces TEXT
);
CREATE TABLE IF NOT EXISTS tickets(
  id INTEGER PRIMARY KEY, space TEXT NOT NULL, family TEXT NOT NULL, proposal TEXT NOT NULL,
  owner TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', release_name TEXT,
  kind TEXT NOT NULL DEFAULT 'change_request'
);
CREATE TABLE IF NOT EXISTS ticket_evidence(
  ticket INTEGER NOT NULL REFERENCES tickets,
  ref TEXT NOT NULL REFERENCES chunks(ref),
  PRIMARY KEY(ticket,ref)
);
CREATE TABLE IF NOT EXISTS runs(
  id TEXT PRIMARY KEY, actor TEXT NOT NULL, operation TEXT NOT NULL,
  data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback(
  id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs, ticket INTEGER NOT NULL REFERENCES tickets
);
CREATE TABLE IF NOT EXISTS outdated_feedback(
  run_id TEXT PRIMARY KEY REFERENCES runs, ticket INTEGER NOT NULL REFERENCES tickets,
  as_of TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', reported_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS outdated_feedback_by_ticket ON outdated_feedback(ticket,as_of);
CREATE TABLE IF NOT EXISTS raw_candidates(
  id INTEGER PRIMARY KEY, space TEXT NOT NULL, source TEXT NOT NULL, digest TEXT NOT NULL,
  start_offset INTEGER NOT NULL, end_offset INTEGER NOT NULL, quote TEXT NOT NULL,
  extraction TEXT NOT NULL, imported_by TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending', revision INTEGER NOT NULL DEFAULT 0,
  approval TEXT, approved_by TEXT, published_ref TEXT REFERENCES chunks(ref),
  UNIQUE(space,digest,start_offset,end_offset)
);
