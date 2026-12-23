import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier

import pytest
from sqlcipher3 import dbapi2 as sql

from lifegit import Conflict, Store, StoreError


KEY = "fictional-test-passphrase'with-quote"


def at(day):
    return datetime.fromisoformat(f"2026-04-{day:02d}T12:00:00+09:00")


@pytest.fixture
def vault(tmp_path):
    with Store(tmp_path / "memory.db", KEY, create=True, clock=lambda: at(8)) as store:
        store.create_topic("虚构旅行计划", policy_id="private", topic_id="T1")
        yield store


def propose(store, request="one", **changes):
    fields = dict(topic_id="T1", kind="observation", content="查询交通路线",
                  valid_from="2026-04-07", author="assistant-A", request_id=request,
                  source_type="self_report", source_quote="昨天查了交通路线。")
    fields.update(changes)
    return store.propose(**fields)


def approve(store, revision):
    store.decide(revision, approve=True, actor="owner")


def record_id(store, revision):
    return store.db.execute("SELECT record_id FROM revisions WHERE revision_id=?", (revision,)).fetchone()[0]


def test_bitemporal_correction_and_count(vault):
    first = propose(vault)
    assert vault.timeline("T1") == []
    approve(vault, first)
    rid = record_id(vault, first)
    vault.clock = lambda: at(10)
    second = propose(vault, "correction", record_id=rid, parent_id=first,
                     valid_from="2026-04-06", reason="记错日期")
    approve(vault, second)
    vault.clock = lambda: at(12)
    third = propose(vault, "new-observation", valid_from="2026-04-12")
    approve(vault, third)
    assert [r["valid_from"] for r in vault.timeline("T1")] == ["2026-04-06", "2026-04-12"]
    assert vault.timeline("T1", as_of=at(9))[0]["valid_from"] == "2026-04-07"
    assert vault.timeline("T1", start="2026-04-07", end="2026-04-07") == []
    assert len(vault.timeline("T1", start="2026-04-07", end="2026-04-07", as_of=at(9))) == 1
    assert len(vault.history(rid)) == 2
    assert vault.history(rid)[0]["recorded_timezone"].endswith("+09:00")


def test_idempotency_and_payload_conflict(vault):
    first = propose(vault)
    assert propose(vault) == first
    with pytest.raises(Conflict):
        propose(vault, content="different")
    assert vault.db.execute("SELECT count(*) FROM records").fetchone()[0] == 1


def test_stale_parent_retained_reject_and_restore(vault):
    first = propose(vault)
    approve(vault, first)
    rid = record_id(vault, first)
    a = propose(vault, "a", record_id=rid, parent_id=first, reason="更正", valid_from="2026-04-06")
    b = propose(vault, "b", record_id=rid, parent_id=first, reason="更正", valid_from="2026-04-05")
    approve(vault, a)
    with pytest.raises(Conflict):
        approve(vault, b)
    assert vault.history(rid)[-1]["status"] == "pending"
    vault.decide(b, approve=False, actor="owner", reason="父版本过期")
    restored = propose(vault, "restore", record_id=rid, parent_id=a, reason="撤销日期纠正")
    approve(vault, restored)
    assert vault.timeline("T1")[0]["valid_from"] == "2026-04-07"
    assert len(vault.history(rid)) == 4
    with pytest.raises(Conflict):
        approve(vault, restored)


def test_concurrent_approval_uses_database_transaction(vault, tmp_path):
    first = propose(vault)
    approve(vault, first)
    rid = record_id(vault, first)
    revisions = [propose(vault, f"concurrent-{n}", record_id=rid, parent_id=first,
                         reason="更正", valid_from=f"2026-04-0{n}") for n in (5, 6)]
    barrier = Barrier(2)

    def worker(revision):
        with Store(tmp_path / "memory.db", KEY, clock=lambda: at(9)) as store:
            barrier.wait(timeout=10)
            try:
                approve(store, revision)
                return "approved"
            except Conflict:
                return "conflict"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(worker, revisions)) == ["approved", "conflict"]
    assert len(vault.timeline("T1", as_of=at(9))) == 1


def test_encryption_wrong_key_reopen_and_isolated_vault(vault, tmp_path):
    first = propose(vault)
    approve(vault, first)
    path = tmp_path / "memory.db"
    assert not path.read_bytes().startswith(b"SQLite format 3")
    with sqlite3.connect(path) as plain:
        with pytest.raises(sqlite3.DatabaseError):
            plain.execute("SELECT * FROM sqlite_master").fetchall()
    with pytest.raises(StoreError):
        Store(path, "incorrect")
    with Store(path, KEY) as reopened:
        assert len(reopened.timeline("T1")) == 1
    with Store(tmp_path / "private.db", "independent-key", create=True) as private:
        assert private.timeline("T1") == []
    with pytest.raises(FileExistsError):
        Store(path, KEY, create=True)
    assert path.stat().st_mode & 0o777 == 0o600


def test_imprecise_time_and_validation(vault):
    month = propose(vault, precision="month", valid_from="2026-04")
    approve(vault, month)
    assert len(vault.timeline("T1", start="2026-04-30", end="2026-04-30")) == 1
    ongoing = propose(vault, "ongoing", kind="state", precision="range", valid_from="2026-04-01")
    approve(vault, ongoing)
    assert len(vault.timeline("T1", start="2027-01-01")) == 1
    with pytest.raises(ValueError):
        propose(vault, "invalid", valid_from="2026-04-10", valid_to="2026-04-01", precision="range")
    with pytest.raises(ValueError):
        vault.timeline("T1", as_of=datetime(2026, 4, 9))
    with pytest.raises(StoreError):
        propose(vault, "missing-topic", topic_id="missing")


def test_parent_integrity_and_immutable_history(vault):
    first = propose(vault)
    approve(vault, first)
    other = propose(vault, "other")
    with pytest.raises(StoreError):
        propose(vault, "bad-parent", record_id=record_id(vault, other), parent_id=first, reason="更正")
    with pytest.raises(sql.IntegrityError):
        vault.db.execute("UPDATE revisions SET content='changed'")
    with pytest.raises(sql.IntegrityError):
        vault.db.execute("DELETE FROM decisions")
    vault.clock = lambda: at(7)
    with pytest.raises(StoreError):
        approve(vault, other)


def test_schema_version_and_missing_file(tmp_path):
    with pytest.raises(StoreError):
        Store(tmp_path / "missing.db", KEY)
    path = tmp_path / "future.db"
    with Store(path, KEY, create=True) as store:
        store.db.execute("PRAGMA user_version=999")
    with pytest.raises(StoreError, match="unsupported schema"):
        Store(path, KEY)


def test_v1_upgrade_saves_pending_and_preserves_conflicts(tmp_path):
    from importlib.resources import files
    path = tmp_path / 'legacy.db'
    schema = files('lifegit').joinpath('schema.sql').read_text().split('CREATE TABLE trust_events')[0]
    db = sql.connect(str(path), isolation_level=None)
    db.execute("PRAGMA key = 'legacy-key'")
    db.executescript(schema + 'PRAGMA user_version = 1;')
    db.close()
    # Build an actual v1 fixture without invoking the v2 opener.
    legacy = Store.__new__(Store)
    legacy.clock = lambda: at(8)
    legacy.db = sql.connect(str(path), isolation_level=None)
    legacy.db.row_factory = sql.Row
    legacy.db.execute("PRAGMA key = 'legacy-key'")
    legacy.create_topic('旧库', policy_id='local-owner', topic_id='T1')
    first = propose(legacy)
    approve(legacy, first)
    rid = record_id(legacy, first)
    pending = propose(legacy, 'pending', record_id=rid,parent_id=first,reason='修订')
    stale = propose(legacy, 'stale', record_id=rid,parent_id=first,reason='冲突')
    legacy.close()
    with Store(path, 'legacy-key', clock=lambda: at(9)) as upgraded:
        assert upgraded.db.execute('PRAGMA user_version').fetchone()[0] == 3
        assert upgraded.revision(pending)['status'] == 'approved'
        assert upgraded.revision(stale)['status'] == 'rejected'
        assert upgraded.pending('T1') == []
        assert upgraded.timeline('T1')[0]['revision_id'] == pending
        assert len(upgraded.history(rid)) == 3
    with Store(path, 'legacy-key', clock=lambda: at(10)) as reopened:
        assert len(reopened.history(rid)) == 3


def test_dispute_survives_reopen_and_preserves_historical_state(vault, tmp_path):
    first = propose(vault)
    approve(vault, first)
    rid = record_id(vault, first)
    vault.clock = lambda: at(10)
    vault.flag_untrusted(rid, revision_id=first, reason='用户异议', actor='local-owner')
    snapshot = vault.timeline('T1', as_of=at(9))[0]
    assert snapshot['trust_status_at_time'] == 'trusted'
    assert snapshot['current_trust_status'] == 'untrusted'
    assert vault.timeline('T1') == []
    with pytest.raises(sql.IntegrityError):
        vault.db.execute("UPDATE trust_events SET status='trusted'")
    with pytest.raises(sql.IntegrityError):
        vault.db.execute('DELETE FROM trust_events')
    with Store(tmp_path / 'memory.db', KEY, clock=lambda: at(11)) as reopened:
        assert reopened.trust_status(rid) == 'untrusted'
        assert reopened.timeline('T1') == []
        reopened.review_trust(rid, revision_id=first, expected_head=first,
                             expected_objection=reopened.trust_history(rid)[-1]['sequence'])
        assert len(reopened.timeline('T1')) == 1
    assert vault.trust_status(rid) == 'trusted'


def test_historical_snapshot_replays_trust_and_versions(vault):
    def month(number):
        return datetime.fromisoformat(f'2026-{number:02d}-15T12:00:00+09:00')
    vault.clock = lambda: month(1)
    original = propose(vault,valid_from='2026-01-01',content='一月记忆')
    approve(vault, original)
    rid = record_id(vault, original)
    vault.clock = lambda: month(2)
    vault.flag_untrusted(rid,revision_id=original,reason='二月异议',actor='owner')
    assert vault.timeline('T1') == []
    feb = vault.timeline('T1',as_of=month(2))[0]
    assert feb['trust_status'] == feb['trust_status_at_time'] == 'untrusted'
    vault.clock = lambda: month(3)
    revision = vault.save_confirmed(actor='assistant',decision_reason='默认保存',
        topic_id='T1',kind='observation',content='三月更正',valid_from='2026-01-01',author='assistant',
        request_id='march',source_type='self_report',source_quote='更正原话',record_id=rid,parent_id=original,reason='用户更正')
    vault.review_trust(rid,revision_id=revision,expected_head=original,
        expected_objection=vault.trust_history(rid)[-1]['sequence'])
    jan = vault.timeline('T1',as_of=month(1))[0]
    feb = vault.timeline('T1',as_of=month(2))[0]
    march = vault.timeline('T1',as_of=month(3))[0]
    assert (jan['content'],jan['trust_status_at_time']) == ('一月记忆','trusted')
    assert (feb['content'],feb['trust_status_at_time'],feb['current_trust_status']) == ('一月记忆','untrusted','trusted')
    assert (march['content'],march['trust_status_at_time']) == ('三月更正','trusted')
    assert vault.timeline('T1')[0]['revision_id'] == revision
    vault.clock = lambda: month(4)
    vault.flag_untrusted(rid,revision_id=revision,reason='四月再次异议',actor='owner')
    assert vault.timeline('T1') == []
    assert vault.timeline('T1',as_of=month(3))[0]['trust_status_at_time'] == 'trusted'
    assert vault.timeline('T1',as_of=month(3))[0]['current_trust_status'] == 'untrusted'
    assert vault.timeline('T1',as_of=datetime.fromisoformat('2025-12-01T00:00:00Z')) == []


def test_trust_events_reject_clock_rollback(vault):
    first = propose(vault)
    approve(vault,first)
    rid = record_id(vault,first)
    vault.clock = lambda:at(7)
    with pytest.raises(StoreError,match='clock moved backwards'):
        vault.flag_untrusted(rid,revision_id=first,reason='异议',actor='owner')
    assert vault.trust_history(rid) == []
    vault.clock = lambda:at(10)
    vault.flag_untrusted(rid,revision_id=first,reason='异议',actor='owner')
    event = vault.trust_history(rid)[-1]['sequence']
    vault.clock = lambda:at(9)
    with pytest.raises(StoreError,match='clock moved backwards'):
        vault.review_trust(rid,revision_id=first,expected_head=first,expected_objection=event)
    assert vault.trust_status(rid) == 'untrusted'
    assert len(vault.trust_history(rid)) == 1
