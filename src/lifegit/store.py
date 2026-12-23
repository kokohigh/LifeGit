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
            elif version == 1:
                self._migrate_v2()
            elif version not in (2, 3):
                raise StoreError(f"unsupported schema version: {version}")
            if create or version in (1, 2):
                from .spaces import initialize
                initialize(self)
        except Exception as exc:
            self.db.close()
            if isinstance(exc, StoreError):
                raise
            raise StoreError("cannot open database or initialize schema") from exc

    def _migrate_v2(self):
        # Run statements individually: executescript would commit an open transaction.
        with self._transaction():
            if self.db.execute("PRAGMA user_version").fetchone()[0] != 1:
                return
            migration = files("lifegit").joinpath("migration_v2.sql").read_text()
            statement = ""
            for line in migration.splitlines(keepends=True):
                statement += line
                if sql.complete_statement(statement):
                    self.db.execute(statement)
                    statement = ""
            pending = self.db.execute("""SELECT r.* FROM revisions r
                LEFT JOIN decisions d USING(revision_id) WHERE d.revision_id IS NULL
                ORDER BY r.recorded_at,r.rowid""").fetchall()
            for revision in pending:
                head = self._head(revision["record_id"])
                current = head["revision_id"] if head else None
                self.decide(revision["revision_id"], approve=revision["parent_id"] == current,
                    actor="system:migration-v2", reason="默认直接保存；过期冲突保留在历史中")
            self.db.execute("PRAGMA user_version = 2")

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @contextmanager
    def _transaction(self):
        nested = self.db.in_transaction
        savepoint = "nested_" + uuid4().hex
        self.db.execute(f"SAVEPOINT {savepoint}" if nested else "BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute(f"RELEASE {savepoint}" if nested else "COMMIT")
        except BaseException:
            if nested:
                self.db.execute(f"ROLLBACK TO {savepoint}")
                self.db.execute(f"RELEASE {savepoint}")
            else:
                self.db.execute("ROLLBACK")
            raise

    def create_topic(self, title, *, policy_id, topic_id=None):
        if not title.strip() or not policy_id.strip():
            raise ValueError("title and policy_id are required")
        topic_id = topic_id or str(uuid4())
        with self._transaction():
            self.db.execute("INSERT INTO topics VALUES (?,?,?)", (topic_id, title, policy_id))
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='topic_spaces'").fetchone():
                self.db.execute("INSERT INTO topic_spaces VALUES (?, 'general')", (topic_id,))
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
                parent_id=None, valid_to=None, precision="day", needs_confirmation=False):
        if type(needs_confirmation) is not bool:
            raise ValueError("needs_confirmation must be boolean")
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
        request_data = dict(topic_id=topic_id, kind=kind, content=content,
            valid_from=start, valid_to=end, precision=precision, author=author,
            source_type=source_type, source_quote=source_quote, source_ref=source_ref,
            reason=reason, record_id=record_id, parent_id=parent_id)
        if needs_confirmation:
            request_data["needs_confirmation"] = True
        payload = json.dumps(request_data, ensure_ascii=False, sort_keys=True)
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

    def save_owner(self, **payload):
        """Save explicit owner input atomically; never expose to assistants."""
        payload["author"] = "local-owner"
        return self.save_confirmed(actor="local-owner", decision_reason="本人直接保存", **payload)

    def save_confirmed(self, *, actor, decision_reason, **payload):
        """Commit a direct statement and its acceptance atomically."""
        with self._transaction():
            revision_id = self.propose(**payload)
            decision = self.db.execute(
                "SELECT action FROM decisions WHERE revision_id=?", (revision_id,)
            ).fetchone()
            if decision:
                if decision["action"] != "approved":
                    raise Conflict("record was already rejected")
            elif self.trust_status(self.revision(revision_id)["record_id"]) == "trusted":
                self.decide(revision_id, approve=True, actor=actor, reason=decision_reason)
            else:
                revision = self.revision(revision_id)
                head = self._head(revision["record_id"])
                if revision["parent_id"] != (head["revision_id"] if head else None):
                    raise Conflict("stale parent")
        return revision_id

    def trust_status(self, record_id):
        row = self.db.execute("SELECT status FROM trust_events WHERE record_id=? ORDER BY sequence DESC LIMIT 1",
                              (record_id,)).fetchone()
        return row[0] if row else "trusted"

    def trust_history(self, record_id):
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM trust_events WHERE record_id=? ORDER BY sequence", (record_id,))]

    def _trust_timestamp(self):
        at = timestamp(self.clock())
        latest_trust = self.db.execute("SELECT MAX(recorded_at) FROM trust_events").fetchone()[0]
        latest_decision = self.db.execute("SELECT MAX(decided_at) FROM decisions").fetchone()[0]
        if any(latest and at < latest for latest in (latest_trust, latest_decision)):
            raise StoreError("clock moved backwards; trust history cannot be backdated")
        return at

    def flag_untrusted(self, record_id, *, revision_id, reason, actor):
        if not isinstance(reason, str) or not reason.strip() or not actor.strip():
            raise ValueError("objection reason and actor required")
        with self._transaction():
            head = self._head(record_id)
            if not head or head["revision_id"] != revision_id:
                raise Conflict("record changed; refresh before disputing")
            if self.trust_status(record_id) == "untrusted":
                return
            self.db.execute("INSERT INTO trust_events(record_id,revision_id,status,actor,reason,recorded_at) VALUES (?,?,?,?,?,?)",
                (record_id, revision_id, "untrusted", actor, reason, self._trust_timestamp()))

    def review_trust(self, record_id, *, revision_id, expected_head, expected_objection, reason=""):
        """Owner-only approval; selects the exact current or pending revision."""
        with self._transaction():
            head = self._head(record_id)
            if not head or head["revision_id"] != expected_head or self.trust_status(record_id) != "untrusted":
                raise Conflict("review state changed")
            if self.trust_history(record_id)[-1]["sequence"] != expected_objection:
                raise Conflict("objection changed; refresh before reviewing")
            selected = self.revision(revision_id)
            if not selected or selected["record_id"] != record_id:
                raise StoreError("revision does not belong to this record")
            if selected["status"] == "pending":
                self.decide(revision_id, approve=True, actor="local-owner", reason=reason)
            elif revision_id != expected_head:
                raise Conflict("review must select current or pending revision")
            self.db.execute("INSERT INTO trust_events(record_id,revision_id,status,actor,reason,recorded_at) VALUES (?,?,?,?,?,?)",
                (record_id, revision_id, "trusted", "local-owner", reason, self._trust_timestamp()))
            # Unselected candidates cannot remain as ordinary approval tasks.
            for row in self.db.execute("""SELECT r.revision_id FROM revisions r LEFT JOIN decisions d USING(revision_id)
                    WHERE r.record_id=? AND d.revision_id IS NULL""", (record_id,)).fetchall():
                self.decide(row[0], approve=False, actor="local-owner", reason="本人已选择其他版本")

    def disputed(self, topic_id):
        result = []
        for row in self.db.execute("SELECT record_id FROM records WHERE topic_id=?", (topic_id,)):
            record_id = row[0]
            if self.trust_status(record_id) == "untrusted":
                current = self.revision(self._head(record_id)["revision_id"])
                result.append({"record_id": record_id, "current": current,
                    "objection": self.trust_history(record_id)[-1],
                    "candidates": [r for r in self.pending(topic_id) if r["record_id"] == record_id]})
        return result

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
        return [dict(row, trust_status=self.trust_status(record_id)) for row in self.db.execute("""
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
        # Revisions and trust events must use the same cutoff. Current authorization is
        # enforced by callers, independently of this historical data snapshot.
        return [dict(row) for row in self.db.execute("""
            WITH ranked AS (
                SELECT r.*, rec.topic_id,rec.kind,t.policy_id,d.decided_at AS approved_at,
                       ROW_NUMBER() OVER (PARTITION BY r.record_id ORDER BY d.sequence DESC) AS rank
                FROM revisions r JOIN records rec USING(record_id)
                JOIN topics t USING(topic_id) JOIN decisions d USING(revision_id)
                WHERE rec.topic_id=? AND d.action='approved' AND d.decided_at<=?
            ), snapshot AS (
                SELECT *, COALESCE((SELECT status FROM trust_events te
                    WHERE te.record_id=ranked.record_id AND te.recorded_at<=?
                    ORDER BY te.sequence DESC LIMIT 1),'trusted') AS trust_status,
                    COALESCE((SELECT status FROM trust_events te
                    WHERE te.record_id=ranked.record_id ORDER BY te.sequence DESC LIMIT 1),
                    'trusted') AS current_trust_status
                FROM ranked WHERE rank=1
            )
            SELECT *, trust_status AS trust_status_at_time FROM snapshot
            WHERE (? OR current_trust_status='trusted') AND valid_from<=?
            AND (valid_to IS NULL OR valid_to>=?) ORDER BY valid_from,record_id
        """, (topic_id, cutoff, cutoff, as_of is not None, end, start))]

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
        return dict(row, trust_status=self.trust_status(row["record_id"])) if row else None
