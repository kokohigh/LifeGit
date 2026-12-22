"""Encrypted storage with immutable proposals and serialized approval events."""

import calendar
import json
import os
from contextlib import contextmanager
from datetime import date, datetime, timezone
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from sqlcipher3 import dbapi2 as sql


class StoreError(Exception):
    """Invalid operation or unavailable store."""


class Conflict(StoreError):
    """The proposal's parent is no longer the approved head."""


def timestamp(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("timestamps must include a timezone")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def bounds(start, end, precision):
    if precision == "month":
        first = datetime.strptime(start, "%Y-%m").date().replace(day=1)
        if start != first.strftime("%Y-%m") or end is not None:
            raise ValueError("month requires YYYY-MM and no explicit end")
        return first.isoformat(), first.replace(
            day=calendar.monthrange(first.year, first.month)[1]
        ).isoformat()
    if precision not in {"day", "range"}:
        raise ValueError("unknown time precision")
    first = date.fromisoformat(start).isoformat()
    last = date.fromisoformat(end).isoformat() if end else None
    if precision == "day":
        if last and last != first:
            raise ValueError("day precision cannot span multiple days")
        last = first
    if last and last < first:
        raise ValueError("valid_to precedes valid_from")
    return first, last


class Store:
    """Owner-side API. Callers must enforce authorization before exposing it.

    Each instance owns one connection; use a separate instance per thread.
    The clock is injectable for deterministic historical tests, never via MCP.
    """

    def __init__(self, path, passphrase, *, create=False, clock=None):
        if not isinstance(passphrase, str) or not passphrase.strip():
            raise ValueError("a nonempty passphrase is required")
        path = Path(path)
        if path.is_symlink():
            raise StoreError("database symlinks are not supported")
        if create:
            # Exclusive creation avoids accidentally replacing an existing vault.
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        elif not path.is_file():
            raise StoreError("database does not exist; initialize it explicitly")
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.db = sql.connect(str(path), isolation_level=None, timeout=10)
        self.db.row_factory = sql.Row
        try:
            self.db.execute("PRAGMA key = '" + passphrase.replace("'", "''") + "'")
            if not self.db.execute("PRAGMA cipher_version").fetchone():
                raise StoreError("SQLCipher is required; plaintext fallback is disabled")
            self.db.execute("SELECT count(*) FROM sqlite_master").fetchone()
            self.db.execute("PRAGMA foreign_keys = ON")
            self.db.execute("PRAGMA temp_store = MEMORY")
            self.db.execute("PRAGMA synchronous = FULL")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if create:
                self.db.executescript("BEGIN IMMEDIATE;\n" + files("lifegit").joinpath(
                    "schema.sql").read_text() + "\nCOMMIT;")
            elif version != 1:
                raise StoreError(f"unsupported schema version: {version}")
        except Exception as exc:
            self.db.close()
            if isinstance(exc, StoreError):
                raise
            raise StoreError("cannot open database or initialize schema") from exc

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @contextmanager
    def _transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def create_topic(self, title, *, policy_id, topic_id=None):
        if not title.strip() or not policy_id.strip():
            raise ValueError("title and policy_id are required")
        topic_id = topic_id or str(uuid4())
        with self._transaction():
            self.db.execute("INSERT INTO topics VALUES (?,?,?)", (topic_id, title, policy_id))
        return topic_id

    def _head(self, record_id):
        row = self.db.execute("""
            SELECT r.* FROM revisions r JOIN decisions d USING(revision_id)
            WHERE r.record_id=? AND d.action='approved'
            ORDER BY d.sequence DESC LIMIT 1
        """, (record_id,)).fetchone()
        return dict(row) if row else None

    def propose(self, *, topic_id, kind, content, valid_from, author, request_id,
                source_type, source_quote, source_ref="", reason="", record_id=None,
                parent_id=None, valid_to=None, precision="day"):
        if not all(isinstance(v, str) and v.strip() for v in
                   (content, author, request_id, source_quote)):
            raise ValueError("content, author, request_id and source_quote are required")
        if kind not in {"event", "observation", "state"}:
            raise ValueError("unknown record kind")
        if source_type not in {"self_report", "document", "inference"}:
            raise ValueError("unknown source type")
        if parent_id and (not record_id or not reason.strip()):
            raise ValueError("corrections require record_id and reason")
        start, end = bounds(valid_from, valid_to, precision)
        payload = json.dumps(dict(topic_id=topic_id, kind=kind, content=content,
            valid_from=start, valid_to=end, precision=precision, author=author,
            source_type=source_type, source_quote=source_quote, source_ref=source_ref,
            reason=reason, record_id=record_id, parent_id=parent_id),
            ensure_ascii=False, sort_keys=True)
        with self._transaction():
            previous = self.db.execute(
                "SELECT revision_id,request_payload FROM revisions WHERE author=? AND request_id=?",
                (author, request_id)).fetchone()
            if previous:
                if previous["request_payload"] != payload:
                    raise Conflict("request_id was already used for different content")
                return previous["revision_id"]
            if not self.db.execute("SELECT 1 FROM topics WHERE topic_id=?", (topic_id,)).fetchone():
                raise StoreError("unknown topic")
            if record_id:
                record = self.db.execute("SELECT * FROM records WHERE record_id=?", (record_id,)).fetchone()
                if not record or (record["topic_id"], record["kind"]) != (topic_id, kind):
                    raise StoreError("record does not belong to this topic and kind")
                if not parent_id:
                    raise ValueError("existing records require a parent revision")
                parent = self.db.execute("SELECT record_id FROM revisions WHERE revision_id=?", (parent_id,)).fetchone()
                if not parent or parent[0] != record_id:
                    raise StoreError("parent must belong to the same record")
            else:
                record_id = str(uuid4())
                self.db.execute("INSERT INTO records VALUES (?,?,?)", (record_id, topic_id, kind))
            now = self.clock()
            revision_id = str(uuid4())
            self.db.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (revision_id, record_id, parent_id, content, start, end, precision,
                 source_type, source_quote, source_ref, author, reason,
                 timestamp(now), now.isoformat(), request_id, payload))
        return revision_id

    def decide(self, revision_id, *, approve, actor, reason=""):
        """Trusted local-owner operation; never expose directly to assistants."""
        if not actor.strip():
            raise ValueError("actor is required")
        with self._transaction():
            revision = self.db.execute("SELECT * FROM revisions WHERE revision_id=?", (revision_id,)).fetchone()
            if not revision:
                raise StoreError("unknown revision")
            if self.db.execute("SELECT 1 FROM decisions WHERE revision_id=?", (revision_id,)).fetchone():
                raise Conflict("proposal already decided")
            head = self._head(revision["record_id"])
            if approve and revision["parent_id"] != (head["revision_id"] if head else None):
                raise Conflict("stale parent; proposal retained for review")
            now = self.clock()
            at = timestamp(now)
            latest = self.db.execute("SELECT MAX(decided_at) FROM decisions").fetchone()[0]
            if at < revision["recorded_at"] or (latest and at < latest):
                raise StoreError("clock moved backwards; approval history cannot be backdated")
            self.db.execute("INSERT INTO decisions(revision_id,action,actor,reason,decided_at,decided_timezone) VALUES (?,?,?,?,?,?)",
                (revision_id, "approved" if approve else "rejected", actor, reason, at, now.isoformat()))

    def history(self, record_id):
        return [dict(row) for row in self.db.execute("""
            SELECT r.*, rec.kind, rec.topic_id, COALESCE(d.action,'pending') AS status,
                   d.decided_at, d.sequence AS decision_sequence, d.actor AS decided_by, d.reason AS decision_reason,
                   CASE WHEN d.action='approved' THEN d.decided_at END AS approved_at
            FROM revisions r JOIN records rec USING(record_id) LEFT JOIN decisions d USING(revision_id)
            WHERE r.record_id=? ORDER BY r.recorded_at,r.rowid
        """, (record_id,))]

    def timeline(self, topic_id, *, start=None, end=None, as_of=None):
        start = date.fromisoformat(start).isoformat() if start else "0001-01-01"
        end = date.fromisoformat(end).isoformat() if end else "9999-12-31"
        if end < start:
            raise ValueError("query end precedes start")
        cutoff = timestamp(as_of or self.clock())
        # Choose the approved revision BEFORE filtering its valid-time interval.
        return [dict(row) for row in self.db.execute("""
            WITH ranked AS (
                SELECT r.*, rec.topic_id,rec.kind,t.policy_id,d.decided_at AS approved_at,
                       ROW_NUMBER() OVER (PARTITION BY r.record_id ORDER BY d.sequence DESC) AS rank
                FROM revisions r JOIN records rec USING(record_id)
                JOIN topics t USING(topic_id) JOIN decisions d USING(revision_id)
                WHERE rec.topic_id=? AND d.action='approved' AND d.decided_at<=?
            )
            SELECT * FROM ranked WHERE rank=1 AND valid_from<=?
            AND (valid_to IS NULL OR valid_to>=?) ORDER BY valid_from,record_id
        """, (topic_id, cutoff, end, start))]

    def topics(self):
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM topics ORDER BY rowid")]

    def pending(self, topic_id):
        proposals = [dict(row) for row in self.db.execute("""
            SELECT r.*, rec.topic_id, rec.kind FROM revisions r
            JOIN records rec USING(record_id)
            LEFT JOIN decisions d USING(revision_id)
            WHERE rec.topic_id=? AND d.revision_id IS NULL
            ORDER BY r.recorded_at,r.rowid
        """, (topic_id,))]
        for proposal in proposals:
            head = self._head(proposal["record_id"])
            proposal["current"] = head
            proposal["stale"] = proposal["parent_id"] != (head["revision_id"] if head else None)
        return proposals

    def reviewed(self, topic_id):
        return [dict(row) for row in self.db.execute("""
            SELECT r.revision_id,r.record_id,r.content,d.action,d.decided_at
            FROM revisions r JOIN records rec USING(record_id)
            JOIN decisions d USING(revision_id) WHERE rec.topic_id=?
            ORDER BY d.sequence DESC
        """, (topic_id,))]

    def record_topic(self, record_id):
        row = self.db.execute("SELECT topic_id FROM records WHERE record_id=?", (record_id,)).fetchone()
        return row[0] if row else None

    def revision(self, revision_id):
        row = self.db.execute("""
            SELECT r.*,rec.topic_id,rec.kind,COALESCE(d.action,'pending') AS status,
                   d.decided_at,CASE WHEN d.action='approved' THEN d.decided_at END AS approved_at
            FROM revisions r JOIN records rec USING(record_id)
            LEFT JOIN decisions d USING(revision_id) WHERE r.revision_id=?
        """, (revision_id,)).fetchone()
        return dict(row) if row else None
