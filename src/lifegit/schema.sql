CREATE TABLE topics (
    topic_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    policy_id TEXT NOT NULL
);
CREATE TABLE records (
    record_id TEXT PRIMARY KEY,
    topic_id TEXT NOT NULL REFERENCES topics(topic_id),
    kind TEXT NOT NULL CHECK(kind IN ('event','observation','state'))
);
CREATE TABLE revisions (
    revision_id TEXT PRIMARY KEY,
    record_id TEXT NOT NULL REFERENCES records(record_id),
    parent_id TEXT REFERENCES revisions(revision_id),
    content TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    precision TEXT NOT NULL CHECK(precision IN ('day','month','range')),
    source_type TEXT NOT NULL CHECK(source_type IN ('self_report','document','inference')),
    source_quote TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    author TEXT NOT NULL,
    reason TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    recorded_timezone TEXT NOT NULL,
    request_id TEXT NOT NULL,
    request_payload TEXT NOT NULL,
    UNIQUE(author, request_id),
    CHECK(valid_to IS NULL OR valid_to >= valid_from)
);
CREATE TABLE decisions (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    revision_id TEXT NOT NULL UNIQUE REFERENCES revisions(revision_id),
    action TEXT NOT NULL CHECK(action IN ('approved','rejected')),
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    decided_timezone TEXT NOT NULL
);
CREATE INDEX revisions_record ON revisions(record_id);
CREATE INDEX decisions_time ON decisions(decided_at);
CREATE TRIGGER revisions_no_update BEFORE UPDATE ON revisions
BEGIN SELECT RAISE(ABORT, 'revisions are immutable'); END;
CREATE TRIGGER revisions_no_delete BEFORE DELETE ON revisions
BEGIN SELECT RAISE(ABORT, 'revisions require a dedicated erasure workflow'); END;
CREATE TRIGGER decisions_no_update BEFORE UPDATE ON decisions
BEGIN SELECT RAISE(ABORT, 'decisions are immutable'); END;
CREATE TRIGGER decisions_no_delete BEFORE DELETE ON decisions
BEGIN SELECT RAISE(ABORT, 'decisions require a dedicated erasure workflow'); END;
CREATE TABLE trust_events (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id TEXT NOT NULL REFERENCES records(record_id),
    revision_id TEXT NOT NULL REFERENCES revisions(revision_id),
    status TEXT NOT NULL CHECK(status IN ('trusted','untrusted')),
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX trust_record ON trust_events(record_id,sequence);
CREATE TRIGGER trust_no_update BEFORE UPDATE ON trust_events
BEGIN SELECT RAISE(ABORT, 'trust events are immutable'); END;
CREATE TRIGGER trust_no_delete BEFORE DELETE ON trust_events
BEGIN SELECT RAISE(ABORT, 'trust events require a dedicated erasure workflow'); END;
PRAGMA user_version = 2;
