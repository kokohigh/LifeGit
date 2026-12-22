"""Owner-side terminal interface. Secrets are read using getpass."""

import argparse
import getpass
import json
from datetime import datetime

from sqlcipher3 import dbapi2 as sql

from .store import Store, StoreError


def main():
    parser = argparse.ArgumentParser(description="LifeGit 本地数据库（仅限本人操作）")
    parser.add_argument("--db", required=True, help="数据库路径；普通库和私密库使用不同文件及口令")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="创建加密库")
    topic = sub.add_parser("topic", help="创建主题")
    topic.add_argument("title")
    topic.add_argument("--policy", required=True)
    proposal = sub.add_parser("propose", help="从 JSON 文件提交完整记录快照")
    proposal.add_argument("file")
    decision = sub.add_parser("decide", help="本人审批或驳回提案")
    decision.add_argument("revision_id")
    decision.add_argument("--action", choices=["approve", "reject"], required=True)
    decision.add_argument("--reason", default="")
    timeline = sub.add_parser("timeline")
    timeline.add_argument("topic_id")
    timeline.add_argument("--start")
    timeline.add_argument("--end")
    timeline.add_argument("--as-of", type=datetime.fromisoformat)
    history = sub.add_parser("history")
    history.add_argument("record_id")
    args = parser.parse_args()
    secret = getpass.getpass("数据库口令: ")
    if args.command == "init" and secret != getpass.getpass("再次输入口令: "):
        parser.exit(1, "两次口令不一致\n")
    try:
        with Store(args.db, secret, create=args.command == "init") as store:
            if args.command == "init":
                result = {"initialized": True}
            elif args.command == "topic":
                result = {"topic_id": store.create_topic(args.title, policy_id=args.policy)}
            elif args.command == "propose":
                with open(args.file, encoding="utf-8") as source:
                    result = {"revision_id": store.propose(**json.load(source))}
            elif args.command == "decide":
                store.decide(args.revision_id, approve=args.action == "approve",
                             actor="local-owner", reason=args.reason)
                result = {"action": args.action, "revision_id": args.revision_id}
            elif args.command == "timeline":
                result = store.timeline(args.topic_id, start=args.start, end=args.end, as_of=args.as_of)
            else:
                result = store.history(args.record_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except sql.Error:
        parser.exit(1, "操作失败: 数据库约束冲突或数据库不可用\n")
    except (StoreError, ValueError, TypeError, OSError) as exc:
        parser.exit(1, f"操作失败: {exc}\n")
