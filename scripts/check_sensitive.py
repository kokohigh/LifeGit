#!/usr/bin/env python3
"""Check complete trees of every outgoing commit without printing matched values."""
import argparse
import ipaddress
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

ZERO = "0" * 40
ALLOWED_HOSTS = {"github.com", "pypi.org", "files.pythonhosted.org", "cryptography.io",
                 "py.sdk.modelcontextprotocol.io", "keyring.readthedocs.io",
                 # Public protocol/client documentation, never deployment hosts.
                 "modelcontextprotocol.io", "platform.muse.ai", "www.meta.com",
                 "meta-models.github.io"}
SECRET_PATTERNS = [
    re.compile(r"-----BEGIN (?:[A-Z ]*PRIVATE KEY|OPENSSH PRIVATE KEY)-----"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16}|sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{15,})\b"),
]
MEDICAL = re.compile("手术|术后|恢复期|疼痛|有点疼|复诊|健康助手|健康主题|自动诊断")
LITERAL_CREDENTIAL = re.compile(r'''(?i)\b(?:password|passphrase|api_key|access_token|client_secret|client_token)\b["']?\s*[:=]\s*["']([A-Za-z0-9_+./=-]{16,})["']''')
SENSITIVE_NAMES = re.compile(r"(?:^|/)(?:\.env(?:\..*)?|.*\.(?:pem|key|p12|pfx|db|sqlite|sqlite3|bundle)|credentials\.enc|.*(?:private-ops|production-notes|secrets-local).*)(?:$|/)", re.I)


def git(*args, input=None, check=True):
    return subprocess.run(["git", *args], input=input, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=check).stdout


def example_host(host):
    return (host in {"localhost", "example.com", "example.org", "example.net"}
            or host.endswith((".example", ".invalid", ".test", ".localhost"))
            or any(host.endswith("." + base) for base in ("example.com", "example.org", "example.net")))


def load_policy():
    configured = git("config", "--get", "lifegit.securityPolicy", check=False).decode().strip()
    if not configured:
        return []
    path = Path(configured)
    if not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError("Local security policy is missing or not private")
    data = json.loads(path.read_text())
    return [value for value in data["forbidden_literals"] if value]


def inspect_text(path, data, forbidden=()):
    issues = []
    if SENSITIVE_NAMES.search(path):
        issues.append((1, "sensitive artifact filename"))
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return issues + [(1, "binary artifact requires separate review")]
    if b"\0" in data:
        return issues + [(1, "binary artifact requires separate review")]
    for number, line in enumerate(text.splitlines(), 1):
        if any(value in line for value in forbidden):
            issues.append((number, "private deployment locator"))
        if any(pattern.search(line) for pattern in SECRET_PATTERNS):
            issues.append((number, "credential-shaped value"))
        for match in LITERAL_CREDENTIAL.finditer(line):
            synthetic = path.startswith("tests/") and match[1].lower().startswith(("synthetic", "fictional", "replacement", "test-"))
            if not synthetic:
                issues.append((number, "literal credential value"))
        if MEDICAL.search(line) and path != "scripts/check_sensitive.py":
            issues.append((number, "medical example must use an everyday scenario"))
        if re.search(r"/(?:Users|home)/[^/\s\"']+", line):
            issues.append((number, "personal home directory"))
        for address in re.findall(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})", line):
            if not example_host(address.lower()) and not address.lower().endswith("users.noreply.github.com"):
                issues.append((number, "non-example email address"))
        for value in re.findall(r"https?://[^\s\"'<>`]+", line):
            if path.endswith(".template") and re.search(r"@[A-Z_]+@", value):
                continue
            try:
                parsed = urlsplit(value)
                host = (parsed.hostname or "").lower()
            except ValueError:
                issues.append((number, "invalid URL"))
                continue
            if not host or "$" in host or "{" in host:
                continue
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                loopback = False
            if not (loopback or example_host(host) or host in ALLOWED_HOSTS):
                issues.append((number, "non-example deployment URL"))
            synthetic_auth = path.startswith("tests/") and parsed.username == "user" and parsed.password == "pass" and (loopback or example_host(host))
            if parsed.password and not synthetic_auth:
                issues.append((number, "embedded URL credential"))
        for address in re.findall(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])", line):
            try:
                ip = ipaddress.ip_address(address)
            except ValueError:
                continue
            if not ip.is_loopback and address not in {"0.0.0.0", "192.0.2.1", "198.51.100.1", "203.0.113.1"}:
                issues.append((number, "non-example IP address"))
    return sorted(set(issues))


def inspect_tree(ref, forbidden):
    issues = []
    for entry in git("ls-tree", "-rz", ref).split(b"\0"):
        if not entry:
            continue
        metadata, raw_path = entry.split(b"\t", 1)
        mode, kind, oid = metadata.decode().split()
        path = raw_path.decode("utf-8", "replace")
        if kind != "blob" or mode == "120000":
            issues.append((path, 1, "symlink or submodule requires separate review"))
            continue
        issues.extend((path, line, reason) for line, reason in inspect_text(path, git("cat-file", "blob", oid), forbidden))
    return issues


def outgoing_commits(remote, updates):
    commits = set()
    for row in updates.splitlines():
        fields = row.split()
        if len(fields) != 4:
            raise ValueError("Invalid pre-push input")
        local_ref, local_oid, remote_ref, remote_oid = fields
        if local_oid == ZERO:
            continue
        # Tags and non-branch refs are intentionally refused; this workflow publishes branches only.
        if not remote_ref.startswith("refs/heads/") or git("cat-file", "-t", local_oid).strip() != b"commit":
            raise ValueError("Only branch pushes are supported; review other refs separately")
        if remote_oid != ZERO:
            args = [local_oid, "^" + remote_oid]
        else:
            args = [local_oid, "--not", "--remotes=" + remote]
        commits.update(git("rev-list", *args).decode().splitlines())
    return sorted(commits)


def check_commits(commits, forbidden):
    failed = False
    for commit in commits:
        metadata = git("show", "-s", "--format=%ae%n%ce%n%B", commit).decode()
        emails = metadata.splitlines()[:2]
        if any(not email.endswith("@users.noreply.github.com") for email in emails):
            print(f"{commit[:12]}: metadata: use a GitHub noreply identity", file=sys.stderr)
            failed = True
        for line, reason in inspect_text("commit-message.txt", "\n".join(metadata.splitlines()[2:]).encode(), forbidden):
            print(f"{commit[:12]}: message:{line}: {reason}", file=sys.stderr)
            failed = True
        for path, line, reason in inspect_tree(commit, forbidden):
            print(f"{commit[:12]}:{path}:{line}: {reason}", file=sys.stderr)
            failed = True
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--tree")
    group.add_argument("--range", dest="revision_range")
    group.add_argument("--pre-push", metavar="REMOTE")
    args = parser.parse_args()
    try:
        forbidden = load_policy()
        if args.tree:
            issues = inspect_tree(args.tree, forbidden)
            for path, line, reason in issues:
                print(f"{path}:{line}: {reason}", file=sys.stderr)
            failed, count = bool(issues), 1
        else:
            commits = (outgoing_commits(args.pre_push, sys.stdin.read()) if args.pre_push
                       else git("rev-list", args.revision_range).decode().splitlines())
            failed, count = check_commits(commits, forbidden), len(commits)
        if failed:
            print("Sensitive-information check rejected the push; matched values were not printed.", file=sys.stderr)
            return 1
        print(f"Sensitive-information check passed ({count} complete trees).")
        return 0
    except (ValueError, OSError, subprocess.CalledProcessError, KeyError) as exc:
        # Do not echo subprocess stderr, policy values, remote URLs or exception content.
        print(f"Sensitive-information check failed closed ({type(exc).__name__}).", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
