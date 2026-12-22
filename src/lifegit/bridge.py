"""Topic-scoped assistant capabilities, held only by the unlocked owner service."""

import hashlib
import secrets
import time
from datetime import datetime
from pathlib import Path
from .store import Store, StoreError
import sys



class AccessDenied(Exception):
    pass


PUBLIC_FIELDS = (
    "topic_id", "record_id", "revision_id", "parent_id", "kind", "content",
    "valid_from", "valid_to", "precision", "source_type", "source_quote", "source_ref",
    "author", "reason", "recorded_at", "approved_at", "status", "decided_at",
)


def public(row):
    return {name: row[name] for name in PUBLIC_FIELDS if name in row}


class Bridge:
    def __init__(self, server):
        self.server = server
        self.grants = {}
        self.challenges = {}
        self._clients = None

    def clear(self):
        self.grants.clear()
        self.challenges.clear()

    def create(self, *, label, topic_ids, read=True, history=False, minutes=60):
        if not isinstance(label, str) or not label.strip() or len(label) > 100:
            raise ValueError("invalid assistant name")
        if (not isinstance(topic_ids, list) or not topic_ids
                or any(not isinstance(t, str) for t in topic_ids)):
            raise ValueError("select at least one topic")
        if type(read) is not bool or type(history) is not bool or (history and not read):
            raise ValueError("history requires read permission")
        if type(minutes) is not int or not 1 <= minutes <= 240:
            raise ValueError("grant lifetime must be 1–240 minutes")
        allowed = {topic["topic_id"] for topic in self.server.store.topics()}
        if not set(topic_ids) <= allowed:
            raise ValueError("unknown topic")
        token = secrets.token_urlsafe(32)
        grant_id = secrets.token_hex(12)
        grant = dict(grant_id=grant_id, label=label.strip(), topic_ids=sorted(set(topic_ids)),
                     read=read, history=history, expires_at=time.time() + minutes * 60,
                     deadline=time.monotonic() + minutes * 60,
                     author=f"assistant:{grant_id}:{label.strip()}")
        self.grants[token] = grant
        return {**self.describe(grant), "config": self.config({"LIFEGIT_TOKEN": token})}

    @staticmethod
    def describe(grant):
        return {key: grant[key] for key in
                ("grant_id", "label", "topic_ids", "read", "history", "expires_at")}

    def active(self):
        self.grants = {key: grant for key, grant in self.grants.items()
                       if grant["deadline"] > time.monotonic()}
        return [self.describe(grant) for grant in self.grants.values()]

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
        if tool == "end_access":
            if arguments:
                raise ValueError("unexpected arguments")
            self.grants.pop(token, None)
            return {"ended": True}
        if tool == "access_status":
            if arguments:
                raise ValueError("unexpected arguments")
            return self.describe(grant)
        if tool == "list_topics":
            if arguments:
                raise ValueError("list_topics takes no arguments")
            result = {"topics": [{"topic_id": t["topic_id"], "title": t["title"]}
                for t in store.topics() if t["topic_id"] in grant["topic_ids"]]}
        elif tool == "get_timeline":
            self.check_topic(grant, arguments["topic_id"])
            if not grant["read"]:
                raise AccessDenied("该操作不在授权范围内。")
            allowed = {"topic_id", "start", "end", "as_of"}
            if set(arguments) - allowed:
                raise ValueError("unknown timeline arguments")
            cutoff = arguments.get("as_of")
            rows = store.timeline(arguments["topic_id"], start=arguments.get("start"),
                end=arguments.get("end"), as_of=datetime.fromisoformat(cutoff) if cutoff else None)
            result = {"records": [public(row) for row in rows]}
        elif tool == "get_history":
            if set(arguments) != {"record_id"} or not grant["history"]:
                raise AccessDenied("该操作不在授权范围内。")
            self.check_topic(grant, store.record_topic(arguments["record_id"]))
            result = {"history": [public(row) for row in store.history(arguments["record_id"])]}
        elif tool == "get_proposal":
            if set(arguments) != {"revision_id"}:
                raise ValueError("revision_id required")
            row = store.revision(arguments["revision_id"])
            if not row or row["author"] != grant["author"]:
                raise AccessDenied("该操作不在授权范围内。")
            self.check_topic(grant, row["topic_id"])
            result = {"proposal": public(row)}
        elif tool == "propose_change":
            # Identity is supplied by the credential, never by model arguments.
            allowed = {"topic_id", "kind", "content", "valid_from", "valid_to", "precision",
                       "source_type", "source_quote", "source_ref", "reason", "request_id",
                       "record_id", "parent_id"}
            if set(arguments) - allowed:
                raise ValueError("unsupported proposal fields")
            self.check_topic(grant, arguments["topic_id"])
            record_id = arguments.get("record_id")
            parent_id = arguments.get("parent_id")
            if record_id:
                self.check_topic(grant, store.record_topic(record_id))
                parent = store.revision(parent_id) if parent_id else None
                if not parent or parent["record_id"] != record_id or parent["status"] != "approved":
                    raise AccessDenied("修订必须引用此记录的已获批父版本。")
            elif parent_id:
                raise ValueError("record_id required with parent_id")
            revision_id = store.propose(**arguments, author=grant["author"])
            row = store.revision(revision_id)
            result = {"proposal": public(row), "message": "提案已保存，需本人在本地界面审批。"}
        else:
            raise AccessDenied("该操作不在授权范围内。")
        # Recheck before returning data if a grant expired during the operation.
        self.authenticate(token)
        return result

    def clients(self):
        if self._clients is None:
            self._clients = self.server.keychain.clients(self.server.path)
        return self._clients

    def pair(self, *, label, topic_ids, passphrase, read=True, history=False, minutes=60):
        # Reuse scope validation without issuing an active assistant lease.
        temporary = self.create(label=label, topic_ids=topic_ids, read=read, history=history, minutes=minutes)
        bootstrap = temporary["config"]["mcpServers"]["lifegit"]["env"]["LIFEGIT_TOKEN"]
        self.grants.pop(bootstrap)
        with Store(self.server.path, passphrase):
            pass
        token = secrets.token_urlsafe(32)
        client_id = secrets.token_hex(12)
        titles = {t["topic_id"]: t["title"] for t in self.server.store.topics() if t["topic_id"] in topic_ids}
        client = dict(client_id=client_id, label=label.strip(), topic_ids=sorted(set(topic_ids)),
                      titles=titles, read=read, history=history, minutes=minutes)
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
        return [{key: c[key] for key in ("client_id", "label", "topic_ids", "read", "history", "minutes")}
                for c in self.clients().values()]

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
        return client

    def pair_call(self, token, tool, arguments):
        client = self.identify(token)
        if tool == "access_info":
            if arguments:
                raise ValueError("unexpected arguments")
            return {key: client[key] for key in ("label", "topic_ids", "titles", "read", "history", "minutes")}
        if tool == "begin_access":
            if set(arguments) - {"topic_ids", "read", "history", "minutes"}:
                raise ValueError("unexpected access arguments")
            topics = arguments.get("topic_ids", client["topic_ids"])
            read = arguments.get("read", client["read"])
            history = arguments.get("history", client["history"] and read)
            minutes = arguments.get("minutes", client["minutes"])
            if (not isinstance(topics, list) or not topics or any(not isinstance(t, str) for t in topics)
                    or not set(topics) <= set(client["topic_ids"]) or type(read) is not bool
                    or type(history) is not bool or (read and not client["read"])
                    or (history and (not read or not client["history"]))
                    or type(minutes) is not int or not 1 <= minutes <= client["minutes"]):
                raise AccessDenied("请求超出首次配对的权限上限。")
            self.challenges = {key: c for key, c in self.challenges.items() if c["deadline"] > time.monotonic()}
            if len(self.challenges) >= 100:
                raise AccessDenied("待确认请求过多，请稍后重试。")
            challenge = secrets.token_urlsafe(32)
            scope = dict(client_id=client["client_id"], topic_ids=sorted(set(topics)),
                         read=read, history=history, minutes=minutes, deadline=time.monotonic()+120)
            self.challenges[challenge] = scope
            titles = "、".join(client["titles"][t] for t in scope["topic_ids"])
            access = "提交提案" + ("、读取获批记录与来源" if read else "") + ("、读取版本历史" if history else "")
            return {"challenge": challenge, "message": f"LifeGit 请求你确认本次访问。客户端：{client['label']}。主题：{titles}。操作：{access}。有效期：{minutes} 分钟。提交内容仍需本人审批。是否允许？"}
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
                         label=client["label"], topic_ids=scope["topic_ids"], read=scope["read"],
                         history=scope["history"], expires_at=time.time()+scope["minutes"]*60,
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
            args = ["--from", "git+https://github.com/kokohigh/LifeGit.git@main", "lifegit-mcp"]
        else:
            command = str(Path(sys.executable).absolute())
            args = ["-m", "lifegit.mcp_server"]
        return {"mcpServers": {"lifegit": {"command": command, "args": args, "env": environment}}}
