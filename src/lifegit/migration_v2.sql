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
