"""Owner-managed organization and fail-closed per-pairing authorization.

No assistant transport exposes mutations in this module. Rules are evaluated on
each operation; leases never cache the effective policy.
"""
from uuid import uuid4

POWERS = ('read', 'read_history', 'create', 'revise', 'dispute')
MODES = ('inherit', 'hidden', 'read', 'write')


def initialize(store):
    with store._transaction():
        store.db.execute('CREATE TABLE IF NOT EXISTS spaces (space_id TEXT PRIMARY KEY, title TEXT NOT NULL, owner_only INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0)')
        store.db.execute('CREATE TABLE IF NOT EXISTS topic_spaces (topic_id TEXT PRIMARY KEY REFERENCES topics(topic_id), space_id TEXT NOT NULL REFERENCES spaces(space_id))')
        store.db.execute('CREATE TABLE IF NOT EXISTS access_rules (client_id TEXT NOT NULL, kind TEXT NOT NULL, target TEXT NOT NULL, mode TEXT NOT NULL, PRIMARY KEY(client_id,kind,target))')
        for sid, title, private in [('general', '通用', 0), ('work', '工作', 0), ('personal', '私人', 0), ('owner', '仅本人私密', 1)]:
            store.db.execute('INSERT OR IGNORE INTO spaces(space_id,title,owner_only) VALUES (?,?,?)', (sid,title,private))
        store.db.execute("INSERT OR IGNORE INTO topic_spaces SELECT topic_id,'general' FROM topics")
        store.db.execute('PRAGMA user_version = 3')


def spaces(store):
    return [dict(r) for r in store.db.execute('SELECT * FROM spaces ORDER BY rowid')]


def save_space(store, *, title, space_id=None, archived=False, owner_only=False):
    if not isinstance(title, str) or not title.strip() or len(title) > 100 or type(archived) is not bool or type(owner_only) is not bool:
        raise ValueError('invalid space')
    with store._transaction():
        if space_id:
            if not store.db.execute('SELECT 1 FROM spaces WHERE space_id=?', (space_id,)).fetchone():
                raise ValueError('unknown space')
            store.db.execute('UPDATE spaces SET title=?,archived=? WHERE space_id=?', (title.strip(),archived,space_id))
        else:
            space_id = str(uuid4())
            store.db.execute('INSERT INTO spaces(space_id,title,owner_only,archived) VALUES (?,?,?,?)', (space_id,title.strip(),owner_only,archived))
    return space_id


def locate(store, kind, target):
    if kind == 'record':
        target = store.record_topic(target)
    if kind in ('topic', 'record'):
        row = store.db.execute('SELECT s.* FROM spaces s JOIN topic_spaces t USING(space_id) WHERE t.topic_id=?', (target,)).fetchone()
    elif kind == 'space':
        row = store.db.execute('SELECT * FROM spaces WHERE space_id=?', (target,)).fetchone()
    else:
        raise ValueError('invalid target')
    if not row:
        raise ValueError('unknown target')
    return dict(row)


def set_rule(store, *, client_id, kind, target, mode):
    if mode not in MODES:
        raise ValueError('invalid permission')
    space = locate(store, kind, target)
    if space['owner_only'] and mode not in ('inherit', 'hidden'):
        raise ValueError('owner-only space cannot be shared')
    with store._transaction():
        if mode == 'inherit':
            store.db.execute('DELETE FROM access_rules WHERE client_id=? AND kind=? AND target=?', (client_id,kind,target))
        else:
            store.db.execute('INSERT OR REPLACE INTO access_rules VALUES (?,?,?,?)', (client_id,kind,target,mode))


def effective(store, client, topic_id, power, record_id=None):
    client = client.get('legacy_scope', client)
    # Keep the immutable pairing identity outside the compatibility snapshot.
    if record_id and power == 'create':
        return False, '单条授权不允许新增同级记忆'
    space = locate(store, 'topic', topic_id)
    if space['owner_only'] or space['archived']:
        return False, '仅本人私密' if space['owner_only'] else '空间已归档'
    chain = [('space',space['space_id']), ('topic',topic_id)]
    if record_id:
        if store.record_topic(record_id) != topic_id:
            return False, '目标不匹配'
        chain.append(('record',record_id))
    rules = []
    for kind, target in chain:
        row = store.db.execute('SELECT mode FROM access_rules WHERE client_id=? AND kind=? AND target=?', (client['client_id'],kind,target)).fetchone()
        if row:
            rules.append((kind,row['mode']))
    if any(mode == 'hidden' for _,mode in rules):
        return False, '显式不可见'
    # A lower write grant cannot override a read-only ancestor.
    if rules:
        allowed = power == 'read' or (power in ('create','revise','dispute') and all(mode == 'write' for _,mode in rules))
        names = {'space':'空间', 'topic':'主题', 'record':'单条记忆', 'read':'只读', 'write':'读写'}
        return allowed, ' → '.join(names[kind]+'：'+names[mode] for kind,mode in rules)
    allowed = topic_id in client.get('topic_ids', []) and bool(client.get(power, client.get('history',False) if power == 'read_history' else False))
    return allowed, '原有五项授权' if allowed else '默认未授权'


def move(store, *, kind, target, destination):
    with store._transaction():
        if kind == 'topic':
            locate(store, 'topic', target)
            dest = locate(store, 'space', destination)
            if dest['archived']:
                raise ValueError('archived destination')
            store.db.execute('UPDATE topic_spaces SET space_id=? WHERE topic_id=?', (destination,target))
        elif kind == 'record':
            locate(store, 'record', target)
            dest = locate(store, 'topic', destination)
            if dest['archived']:
                raise ValueError('archived destination')
            store.db.execute('UPDATE records SET topic_id=? WHERE record_id=?', (destination,target))
        else:
            raise ValueError('invalid move')
        # Movement must never carry an old audience into a new container.
        store.db.execute('DELETE FROM access_rules WHERE kind=? AND target=?', (kind,target))
