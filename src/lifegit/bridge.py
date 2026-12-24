"""Topic-scoped assistant capabilities, held only by the unlocked owner service."""

import hashlib
import secrets
import time
from datetime import datetime
from pathlib import Path
from .store import Store, StoreError
from . import spaces
import sys



class AccessDenied(Exception):
    pass


PUBLIC_FIELDS = (
    "topic_id", "record_id", "revision_id", "parent_id", "kind", "content",
    "valid_from", "valid_to", "precision", "source_type", "source_quote", "source_ref",
    "author", "reason", "recorded_at", "approved_at", "status", "decided_at", "trust_status", "trust_status_at_time", "current_trust_status",
)


def public(row):
    return {name: row[name] for name in PUBLIC_FIELDS if name in row}


PERMISSIONS = ("read", "read_history", "create", "revise", "dispute")


def permissions(scope):
    # Old pairings retain reads only; never infer new write powers from read access.
    return {key: scope.get(key, scope.get("history", False) if key == "read_history" else False)
            for key in PERMISSIONS}


def history_permission(history, read_history):
    if any(value is not None and type(value) is not bool for value in (history, read_history)):
        raise ValueError("history permissions must be boolean")
    if history is not None and read_history is not None and history != read_history:
        raise ValueError("history and read_history disagree")
    return read_history if read_history is not None else (history if history is not None else False)


class Bridge:
    def __init__(self, server):
        self.server = server
        self.grants = {}
        self.challenges = {}
        self._clients = None

    def clear(self):
        self.grants.clear()
        self.challenges.clear()

    def create(self, *, label, topic_ids, read=True, history=None, read_history=None,
               create=False, revise=False, dispute=False, minutes=60, _allow_empty=False):
        if not isinstance(label, str) or not label.strip() or len(label) > 100:
            raise ValueError("invalid assistant name")
        if (not isinstance(topic_ids, list) or (not topic_ids and not _allow_empty)
                or any(not isinstance(t, str) for t in topic_ids)):
            raise ValueError("select at least one topic")
        history = history_permission(history, read_history)
        powers = dict(read=read, read_history=history, create=create, revise=revise, dispute=dispute)
        if any(type(value) is not bool for value in powers.values()) or (history and not read):
            raise ValueError("permissions must be boolean; history requires read")
        if type(minutes) is not int or not 1 <= minutes <= 240:
            raise ValueError("grant lifetime must be 1–240 minutes")
        allowed = {topic["topic_id"] for topic in self.server.store.topics()
                   if not spaces.locate(self.server.store, 'topic', topic['topic_id'])['owner_only']
                   and not spaces.locate(self.server.store, 'topic', topic['topic_id'])['archived']}
        if not set(topic_ids) <= allowed:
            raise ValueError("unknown topic")
        token = secrets.token_urlsafe(32)
        grant_id = secrets.token_hex(12)
        grant = dict(grant_id=grant_id, label=label.strip(), topic_ids=sorted(set(topic_ids)),
                     **powers, history=history, expires_at=time.time() + minutes * 60,
                     deadline=time.monotonic() + minutes * 60,
                     author=f"assistant:{grant_id}:{label.strip()}")
        self.grants[token] = grant
        return {**self.describe(grant), "config": self.config({"LIFEGIT_TOKEN": token})}

    @staticmethod
    def describe(grant):
        return {**{key: grant[key] for key in ("grant_id", "label", "topic_ids", "expires_at")},
                **permissions(grant), "history": permissions(grant)["read_history"]}

    def active(self):
        self.grants = {key: grant for key, grant in self.grants.items()
                       if grant["deadline"] > time.monotonic()}
        return [self.describe(grant) for grant in self.grants.values()]

    def read_visibility(self, topic_id, record_id):
        """Owner-facing current read scope, without credentials or session IDs."""
        store = self.server.store
        clients = list(self.clients().values())
        paired = [client['label'] for client in clients
                  if (not client.get('remote_digest') or client.get('remote_expires_at',0)>time.time())
                  and spaces.effective(store, client, topic_id, 'read', record_id)[0]]
        self.active()  # Expire leases before describing current visibility.
        sessions = []
        for grant in self.grants.values():
            if topic_id not in grant['topic_ids'] or not grant.get('read'):
                continue
            client = next((c for c in clients if c['client_id'] == grant.get('client_id')), None)
            if grant.get('client_id') and client is None:
                continue
            if grant.get('remote') and client.get('remote_expires_at',0)<=time.time():
                continue
            identity = client or {**grant, 'client_id': 'temporary:' + grant['grant_id']}
            if spaces.effective(store, identity, topic_id, 'read', record_id)[0]:
                sessions.append(grant['label'])
        return {'paired': sorted(set(paired)), 'sessions': sorted(set(sessions))}

    def revoke(self, grant_id):
        self.grants = {key: grant for key, grant in self.grants.items()
                       if grant["grant_id"] != grant_id}

    def authenticate(self, token):
        grant = self.grants.get(token)
        if (not grant or self.server.store is None
                or grant["deadline"] <= time.monotonic()):
            raise AccessDenied("授权不可用，请在本地界面解锁并重新授权。")
        if grant.get("client_id") and not any(c["client_id"] == grant["client_id"] for c in self.clients().values()):
            raise AccessDenied("客户端配对已撤销。")
        return grant

    @staticmethod
    def check_topic(grant, topic_id):
        if topic_id not in grant["topic_ids"]:
            raise AccessDenied("该操作不在授权范围内。")

    def call(self, token, tool, arguments):
        grant = self.authenticate(token)
        store = self.server.store
        client = next((c for c in self.clients().values() if c['client_id'] == grant.get('client_id')), None) if grant.get('client_id') else None
        identity = client or {**grant, 'client_id': 'temporary:'+grant['grant_id']}
        def can(topic, power, record=None):
            try:
                return topic in grant['topic_ids'] and bool(grant.get(power)) and spaces.effective(store, identity, topic, power, record)[0]
            except (ValueError, StoreError):
                return False
        def require(topic, power, record=None):
            if not can(topic, power, record):
                raise AccessDenied('该操作不在授权范围内。')
        if tool == "end_access":
            if arguments:
                raise ValueError("unexpected arguments")
            self.grants.pop(token, None)
            return {"ended": True}
        if tool == "access_status":
            if arguments:
                raise ValueError("unexpected arguments")
            return self.describe(grant)
        if tool in ('search_memories', 'summarize_memories', 'get_memory'):
            allowed = {'record_id'} if tool == 'get_memory' else {'query','topic_id','limit'}
            if set(arguments) - allowed:
                raise ValueError('unexpected arguments')
            query = arguments.get('query','')
            limit = arguments.get('limit',50)
            if not isinstance(query,str) or len(query)>1000 or type(limit) is not int or not 1<=limit<=100:
                raise ValueError('invalid search')
            records = []
            for topic in store.topics():
                tid = topic['topic_id']
                if arguments.get('topic_id') and tid != arguments['topic_id']:
                    continue
                # Filter before matching, counting or summarizing. Never expose
                # total database size or parent names for a single-record share.
                for row in store.timeline(tid):
                    if not can(tid,'read',row['record_id']):
                        continue
                    if tool == 'get_memory' and row['record_id'] != arguments.get('record_id'):
                        continue
                    if query.casefold() not in row['content'].casefold():
                        continue
                    records.append(public(row))
            if tool == 'get_memory':
                if not records:
                    raise AccessDenied('该操作不在授权范围内。')
                result = {'record':records[0]}
            elif tool == 'summarize_memories':
                result = {'records':records[:limit], 'count':len(records[:limit]),
                          'summary':'\n'.join(row['valid_from']+': '+row['content'] for row in records[:limit])}
            else:
                result = {'records':records[:limit], 'count':len(records[:limit])}
        elif tool == "list_topics":
            if arguments:
                raise ValueError("list_topics takes no arguments")
            result = {"topics": [{"topic_id": t["topic_id"], "title": t["title"]}
                for t in store.topics() if can(t['topic_id'], 'read')]}
            # Existing adapters can discover single-record shares through their
            # original tool without exposing the real parent title or siblings.
            shared = []
            for topic in store.topics():
                tid = topic['topic_id']
                if tid not in grant['topic_ids'] or can(tid,'read'):
                    continue
                for row in store.timeline(tid):
                    if can(tid,'read',row['record_id']):
                        shared.append(public(row))
            if shared:
                result['shared_records'] = shared[:100]
        elif tool == "get_timeline":
            topic = arguments['topic_id']
            visible = can(topic, 'read')
            if not visible and not any(can(topic, 'read', r[0]) for r in store.db.execute('SELECT record_id FROM records WHERE topic_id=?', (topic,))):
                raise AccessDenied("该操作不在授权范围内。")
            allowed = {"topic_id", "start", "end", "as_of"}
            if set(arguments) - allowed:
                raise ValueError("unknown timeline arguments")
            cutoff = arguments.get("as_of")
            if cutoff is not None and not can(topic, 'read_history'):
                raise AccessDenied("历史快照需要历史读取权限。")
            rows = store.timeline(arguments["topic_id"], start=arguments.get("start"),
                end=arguments.get("end"), as_of=datetime.fromisoformat(cutoff) if cutoff else None)
            result = {"records": [public(row) for row in rows if can(topic, 'read', row['record_id'])
                                  and (cutoff is None or can(topic,'read_history',row['record_id']))]}
        elif tool == "get_history":
            if set(arguments) != {"record_id"} or not grant["read_history"]:
                raise AccessDenied("该操作不在授权范围内。")
            self.check_topic(grant, store.record_topic(arguments["record_id"]))
            require(store.record_topic(arguments['record_id']), 'read_history', arguments['record_id'])
            result = {"history": [public(row) for row in store.history(arguments["record_id"])]}
        elif tool == "get_proposal":
            if set(arguments) != {"revision_id"}:
                raise ValueError("revision_id required")
            row = store.revision(arguments["revision_id"])
            if not row or row["author"] != grant["author"]:
                raise AccessDenied("该操作不在授权范围内。")
            self.check_topic(grant, row["topic_id"])
            require(row['topic_id'], 'read', row['record_id'])
            head = store._head(row['record_id'])
            if head and head['revision_id'] != row['revision_id'] and not can(row['topic_id'],'read_history',row['record_id']):
                raise AccessDenied('历史版本需要历史读取权限。')
            result = {"proposal": public(row)}
        elif tool == "propose_change":
            # Identity is supplied by the credential, never by model arguments.
            allowed = {"topic_id", "kind", "content", "valid_from", "valid_to", "precision",
                       "source_type", "source_quote", "source_ref", "reason", "request_id",
                       "record_id", "parent_id", "needs_confirmation"}
            if set(arguments) - allowed:
                raise ValueError("unsupported proposal fields")
            record_id = arguments.get("record_id")
            parent_id = arguments.get("parent_id")
            required = "revise" if record_id else "create"
            require(arguments['topic_id'], required, record_id)
            if not grant[required]:
                raise AccessDenied("该操作不在授权范围内。")
            if record_id:
                self.check_topic(grant, store.record_topic(record_id))
                parent = store.revision(parent_id) if parent_id else None
                if not parent or parent["record_id"] != record_id or parent["status"] != "approved":
                    raise AccessDenied("修订必须引用此记录的已获批父版本。")
            elif parent_id:
                raise ValueError("record_id required with parent_id")
            # Deprecated needs_confirmation is accepted for older clients, but never gates new memories.
            if "needs_confirmation" in arguments and type(arguments["needs_confirmation"]) is not bool:
                raise ValueError("needs_confirmation must be boolean")
            arguments = {key: value for key, value in arguments.items() if key != "needs_confirmation"}
            revision_id = store.save_confirmed(**arguments, author=grant["author"],
                actor=grant["author"], decision_reason="默认直接保存")
            row = store.revision(revision_id)
            result = {"proposal": public(row), "message":
                "该记忆已被用户提出异议，修改已保存，需本人审批后恢复可信。" if row["trust_status"] == "untrusted" else "已保存到时间线。"}
        elif tool == "flag_untrusted":
            if set(arguments) != {"record_id", "revision_id", "reason"}:
                raise ValueError("record_id, revision_id and reason required")
            self.check_topic(grant, store.record_topic(arguments["record_id"]))
            require(store.record_topic(arguments['record_id']), 'dispute', arguments['record_id'])
            if not grant["dispute"]:
                raise AccessDenied("该操作需要异议权限。")
            store.flag_untrusted(**arguments, actor=grant["author"])
            result = {"record_id": arguments["record_id"], "trust_status": "untrusted",
                      "message": "已标为不可信并移出正常时间线，只有本人审批可恢复可信。"}
        else:
            raise AccessDenied("该操作不在授权范围内。")
        # Recheck before returning data if a grant expired during the operation.
        self.authenticate(token)
        return result

    def clients(self):
        if not self.server.keychain.available:
            return {}
        if self._clients is None:
            self._clients = self.server.keychain.clients(self.server.path)
        return self._clients

    def pair(self, *, label, topic_ids, passphrase, read=True, history=None, read_history=None,
             create=False, revise=False, dispute=False, minutes=60):
        # Reuse scope validation without issuing an active assistant lease.
        temporary = self.create(label=label, topic_ids=topic_ids, read=read, history=history,
                                read_history=read_history, create=create, revise=revise, dispute=dispute, minutes=minutes, _allow_empty=True)
        self.revoke(temporary["grant_id"])
        with Store(self.server.path, passphrase):
            pass
        token = secrets.token_urlsafe(32)
        client_id = secrets.token_hex(12)
        titles = {t["topic_id"]: t["title"] for t in self.server.store.topics() if t["topic_id"] in topic_ids}
        client = dict(client_id=client_id, label=label.strip(), topic_ids=sorted(set(topic_ids)),
                      titles=titles, **permissions(temporary), history=temporary["read_history"], minutes=minutes)
        clients = dict(self.clients())
        clients[hashlib.sha256(token.encode()).hexdigest()] = client
        self.server.keychain.remember(self.server.path, passphrase)
        self.server.keychain.save_clients(self.server.path, clients)
        self._clients = clients
        environment = {"LIFEGIT_CLIENT_TOKEN": token}
        if not self.server.remote:
            environment.update(LIFEGIT_DB=str(self.server.path), LIFEGIT_START_SERVICE="1")
        return {"client_id": client_id, "config": self.config(environment)}

    def paired_clients(self):
        return [{**{key: c[key] for key in ("client_id", "label", "topic_ids", "minutes")},
                 **permissions(c), "history": permissions(c)["read_history"]}
                for c in self.clients().values()]

    def policy_changed(self):
        """Persist discovery ceilings, but keep old grants separate from new rules."""
        clients = {}
        store = self.server.store
        for digest, original in self.clients().items():
            client = dict(original)
            client.setdefault('legacy_scope', dict(client_id=original['client_id'], topic_ids=original['topic_ids'], **permissions(original)))
            topics, titles = [], {}
            enabled = {power: False for power in PERMISSIONS}
            for topic in store.topics():
                tid = topic['topic_id']
                records = [r[0] for r in store.db.execute('SELECT record_id FROM records WHERE topic_id=?', (tid,))]
                topic_powers = {p: spaces.effective(store, client, tid, p)[0] for p in PERMISSIONS}
                record_powers = {p: any(spaces.effective(store, client, tid, p, rid)[0] for rid in records) for p in PERMISSIONS}
                if any(topic_powers.values()) or any(record_powers.values()):
                    topics.append(tid)
                    titles[tid] = topic['title'] if topic_powers['read'] else '单条记忆分享'
                    for p in PERMISSIONS:
                        enabled[p] |= topic_powers[p] or record_powers[p]
            client.update(topic_ids=topics, titles=titles, **enabled, history=enabled['read_history'])
            clients[digest] = client
        if clients:
            self.server.keychain.save_clients(self.server.path, clients)
            self._clients = clients
        # Challenges and leases are discarded so a stale requested ceiling cannot
        # survive movement, policy changes or revocation.
        self.clear()

    def unpair(self, client_id):
        clients = {key: c for key, c in self.clients().items() if c["client_id"] != client_id}
        # Persist revocation first, so a failed credential deletion cannot resurrect a client.
        self.server.keychain.save_clients(self.server.path, clients)
        self._clients = clients
        self.grants = {key: g for key, g in self.grants.items() if g.get("client_id") != client_id}
        self.challenges = {key: c for key, c in self.challenges.items() if c["client_id"] != client_id}
        if not clients:
            self.server.keychain.forget(self.server.path)

    def identify(self, token):
        client = self.clients().get(hashlib.sha256(token.encode()).hexdigest())
        if not client:
            raise AccessDenied("客户端配对不可用或已撤销，请在本地界面配对一次。")
        return {**client, **permissions(client)}

    def pair_call(self, token, tool, arguments):
        client = self.identify(token)
        if tool == "access_info":
            if arguments:
                raise ValueError("unexpected arguments")
            return {key: client[key] for key in ("label", "topic_ids", "titles", "history", "minutes", *PERMISSIONS)}
        if tool == "begin_access":
            if set(arguments) - {"topic_ids", "history", "minutes", *PERMISSIONS}:
                raise ValueError("unexpected access arguments")
            topics = arguments.get("topic_ids", client["topic_ids"])
            requested = {key: arguments.get(key, client[key]) for key in PERMISSIONS}
            if "history" in arguments:
                requested["read_history"] = history_permission(arguments["history"], arguments.get("read_history"))
            elif "read_history" not in arguments and not requested["read"]:
                requested["read_history"] = False
            minutes = arguments.get("minutes", client["minutes"])
            if (not isinstance(topics, list) or not topics or any(not isinstance(t, str) for t in topics)
                    or not set(topics) <= set(client["topic_ids"])
                    or any(type(value) is not bool or (value and not client[key]) for key, value in requested.items())
                    or (requested["read_history"] and not requested["read"])
                    or type(minutes) is not int or not 1 <= minutes <= client["minutes"]):
                raise AccessDenied("请求超出首次配对的权限上限。")
            self.challenges = {key: c for key, c in self.challenges.items() if c["deadline"] > time.monotonic()}
            if len(self.challenges) >= 100:
                raise AccessDenied("待确认请求过多，请稍后重试。")
            challenge = secrets.token_urlsafe(32)
            scope = dict(client_id=client["client_id"], topic_ids=sorted(set(topics)),
                         **requested, history=requested["read_history"], minutes=minutes, deadline=time.monotonic()+120)
            self.challenges[challenge] = scope
            titles = "、".join(client["titles"][t] for t in scope["topic_ids"])
            labels = dict(read="读取获批记录与来源", read_history="读取版本历史与历史快照",
                          create="新增记忆", revise="修改记忆", dispute="记录用户异议")
            access = "、".join(labels[key] for key in PERMISSIONS if requested[key]) or "仅列出授权主题"
            return {"challenge": challenge, "message": f"LifeGit 请求你确认本次访问。客户端：{client['label']}。主题：{titles}。操作：{access}。有效期：{minutes} 分钟。记忆默认直接保存，仅在用户提出异议后标为不可信，由本人审批恢复。是否允许？"}
        if tool in {"complete_access", "cancel_access"}:
            if set(arguments) != {"challenge"}:
                raise ValueError("challenge required")
            scope = self.challenges.get(arguments["challenge"])
            if not scope or scope["client_id"] != client["client_id"] or scope["deadline"] <= time.monotonic():
                raise AccessDenied("确认请求已过期或不可用，请重新申请。")
            self.challenges.pop(arguments["challenge"])
            if tool == "cancel_access":
                return {"cancelled": True}
            # Only the registered MCP adapter sends this after a client elicitation response.
            if self.server.store is None:
                secret = self.server.keychain.recall(self.server.path)
                self.server.store = Store(self.server.path, secret)
                del secret
            lease_token = secrets.token_urlsafe(32)
            lease = dict(grant_id=secrets.token_hex(12), client_id=client["client_id"],
                         label=client["label"], topic_ids=scope["topic_ids"], **permissions(scope),
                         history=scope["read_history"], expires_at=time.time()+scope["minutes"]*60,
                         deadline=time.monotonic()+scope["minutes"]*60,
                         author=f"assistant:{client['client_id']}:{client['label']}")
            self.grants[lease_token] = lease
            return {"access_token": lease_token, "expires_in": scope["minutes"]*60,
                    "scope": self.describe(lease)}
        raise AccessDenied("配对身份不能直接读取或提交记录，需先由客户端确认本次访问。")

    def maintain(self):
        self.grants = {key: g for key, g in self.grants.items() if g["deadline"] > time.monotonic()}
        return any(g.get("client_id") for g in self.grants.values())

    def config(self, environment):
        environment = {"LIFEGIT_URL": self.server.origin, **environment}
        if self.server.remote:
            # Public source install runs on the user's device, never a server-only path.
            command = "uvx"
            args = ["--from", "git+https://github.com/kokohigh/LifeGit.git@df26e0087aa7bbc98c468812e2d35cc27258d715", "lifegit-mcp"]
        else:
            command = str(Path(sys.executable).absolute())
            args = ["-m", "lifegit.mcp_server"]
        return {"mcpServers": {"lifegit": {"command": command, "args": args, "env": environment}}}
