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
CREATE TABLE IF NOT EXISTS clause_conditions(
  ref TEXT PRIMARY KEY REFERENCES chunks(ref), conditions TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clause_values(
  ref TEXT PRIMARY KEY REFERENCES chunks(ref), value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge_retirements(
  ref TEXT NOT NULL REFERENCES chunks(ref), release_seq INTEGER NOT NULL REFERENCES releases,
  effective_from TEXT NOT NULL, reason TEXT NOT NULL, successor TEXT REFERENCES chunks(ref),
  PRIMARY KEY(ref, release_seq)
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

CREATE TABLE IF NOT EXISTS feishu_documents(
  id TEXT PRIMARY KEY, space TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
  revision INTEGER NOT NULL, observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feishu_blocks(
  document TEXT NOT NULL REFERENCES feishu_documents, block_id TEXT NOT NULL,
  position INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(document,block_id)
);
CREATE TABLE IF NOT EXISTS feishu_indexed_sources(
  document TEXT PRIMARY KEY REFERENCES feishu_documents, indexed_doc TEXT NOT NULL UNIQUE REFERENCES docs,
  revision INTEGER NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feishu_source_versions(
  document TEXT NOT NULL REFERENCES feishu_documents, indexed_doc TEXT PRIMARY KEY REFERENCES docs,
  revision INTEGER NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL
);
INSERT OR IGNORE INTO feishu_source_versions SELECT * FROM feishu_indexed_sources;
CREATE TABLE IF NOT EXISTS feishu_batches(
  id INTEGER PRIMARY KEY, document TEXT NOT NULL REFERENCES feishu_documents,
  from_revision INTEGER NOT NULL, to_revision INTEGER NOT NULL,
  from_observed TEXT NOT NULL, to_observed TEXT NOT NULL,
  UNIQUE(document,to_revision)
);
CREATE TABLE IF NOT EXISTS feishu_changes(
  id INTEGER PRIMARY KEY, batch INTEGER NOT NULL REFERENCES feishu_batches,
  block_id TEXT NOT NULL, kind TEXT NOT NULL, before TEXT, after TEXT, context TEXT,
  UNIQUE(batch,block_id)
);
CREATE TABLE IF NOT EXISTS feishu_events(
  id TEXT PRIMARY KEY, document TEXT NOT NULL REFERENCES feishu_documents,
  kind TEXT NOT NULL, created_at TEXT NOT NULL, operators TEXT NOT NULL,
  comment TEXT, batch INTEGER REFERENCES feishu_batches,
  processed INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
  ready_at REAL NOT NULL, last_error TEXT
);
CREATE INDEX IF NOT EXISTS feishu_event_lookup ON feishu_events(document,created_at);
CREATE INDEX IF NOT EXISTS feishu_event_queue ON feishu_events(processed,ready_at);
CREATE INDEX IF NOT EXISTS feishu_event_batch ON feishu_events(batch);
CREATE TABLE IF NOT EXISTS feishu_review_sources(
  change_id INTEGER NOT NULL REFERENCES feishu_changes,
  candidate INTEGER NOT NULL REFERENCES raw_candidates,
  published_by TEXT, published_at TEXT, PRIMARY KEY(change_id,candidate)
);
CREATE TABLE IF NOT EXISTS feishu_bot_messages(
  message_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, question TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
  ready_at REAL NOT NULL, last_error TEXT, reply_to TEXT
);
CREATE TABLE IF NOT EXISTS feishu_message_turns(
  message_id TEXT PRIMARY KEY REFERENCES feishu_bot_messages,
  sender_id TEXT NOT NULL, topic_id TEXT, parent_id TEXT, received_at REAL NOT NULL,
  reply_id TEXT, effective_question TEXT, clarification TEXT
);
CREATE INDEX IF NOT EXISTS feishu_turn_sender ON feishu_message_turns(sender_id,received_at);
CREATE TABLE IF NOT EXISTS feishu_discussion_reviews(
  message_id TEXT PRIMARY KEY REFERENCES feishu_bot_messages,
  project TEXT NOT NULL, candidates TEXT NOT NULL, notified_at TEXT
);
CREATE TABLE IF NOT EXISTS feishu_rule_reviews(
  change_id INTEGER PRIMARY KEY REFERENCES feishu_changes,
  candidate INTEGER NOT NULL UNIQUE REFERENCES raw_candidates,
  family TEXT NOT NULL, amount INTEGER, unit TEXT,
  notified_at TEXT, attempts INTEGER NOT NULL DEFAULT 0, ready_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS feishu_answer_context(
  message_id TEXT PRIMARY KEY REFERENCES feishu_bot_messages,
  ref TEXT NOT NULL REFERENCES chunks(ref),
  shared_source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feishu_feedback(
  id INTEGER PRIMARY KEY, message_id TEXT NOT NULL REFERENCES feishu_answer_context,
  reporter TEXT NOT NULL, correction TEXT NOT NULL, evidence TEXT NOT NULL,
  candidate INTEGER UNIQUE REFERENCES raw_candidates, verification TEXT,
  decision TEXT, regression TEXT, notified_at TEXT,
  notify_after REAL NOT NULL DEFAULT 0,
  owner_notified_at TEXT,
  owner_notify_after REAL NOT NULL DEFAULT 0,
  owner_attempts INTEGER NOT NULL DEFAULT 0,
  UNIQUE(message_id,reporter,correction,evidence)
);

CREATE TABLE IF NOT EXISTS chunk_embeddings(
  model_name TEXT NOT NULL, text_sha256 TEXT NOT NULL, vector BLOB NOT NULL,
  PRIMARY KEY(model_name,text_sha256)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS web_raw_sources(
  space TEXT NOT NULL, digest TEXT NOT NULL, content TEXT NOT NULL,
  PRIMARY KEY(space,digest)
);
CREATE INDEX IF NOT EXISTS rule_windows_by_predecessor ON rule_windows(replaces);
CREATE INDEX IF NOT EXISTS chunks_by_doc_family ON chunks(doc,family);
CREATE INDEX IF NOT EXISTS docs_by_space_release_type ON docs(space,release_seq,source_type);
CREATE INDEX IF NOT EXISTS raw_candidates_by_published_ref ON raw_candidates(published_ref);
CREATE INDEX IF NOT EXISTS runs_by_operation ON runs(operation);
