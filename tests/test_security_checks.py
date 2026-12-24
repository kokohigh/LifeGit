"""Synthetic guard and template checks; never read an external credential."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def test_sensitive_check_positive_negative_and_redaction():
    guard = module("check_sensitive")
    assert guard.inspect_text("docs/example.md", b"https://memory.example.invalid alice@example.com") == []
    token = "ghp_" + "A" * 36
    assert guard.inspect_text("data.txt", token.encode())
    literal = "password" + " = " + repr("unapproved" + "-constant-value")
    assert guard.inspect_text("data.txt", literal.encode())
    assert guard.inspect_text("private-ops/notes.md", b"notes")
    assert guard.inspect_text("image.png", bytes([255, 254]))
    assert guard.inspect_text("notes.md", b"private-locator", ["private-locator"])
    assert guard.inspect_text("notes.md", ("/Users/" + "sample-person/data").encode())
    host = "https" + "://" + "service.corp.tld"
    assert guard.inspect_text("notes.md", host.encode())
    assert guard.inspect_text("notes.md", ".".join(map(str, [10, 9, 8, 7])).encode())
    for _, reason in guard.inspect_text("data.txt", token.encode()):
        assert token not in reason


def test_official_protocol_sources_do_not_allow_private_deployment_hosts():
    guard=module('check_sensitive')
    for url in ['https://modelcontextprotocol.io/specification/2025-11-25/basic/transports',
                'https://platform.muse.ai/docs','https://www.meta.com/en-gb/help/',
                'https://meta-models.github.io/muse-code-sdk/next/']:
        assert guard.inspect_text('docs/remote-mcp.md',url.encode())==[]
    host='https'+ '://private-release.corp.tld'
    assert guard.inspect_text('docs/remote-mcp.md',host.encode())


def test_templates_render_and_reject_missing_or_injected_values():
    renderer = module("render_deploy")
    config = json.loads((ROOT / "deploy/settings.json.example").read_text())
    rendered = renderer.render(config, ROOT / "deploy")
    assert len(rendered) >= 4
    assert all("@APP_ROOT@" not in value for value in rendered.values())
    assert "--port 18797" in rendered["lifegit.service"]
    assert "User=memory-demo" in rendered["lifegit.service"]
    assert "return 503" in rendered["nginx-http.conf"]
    assert "listen 443 ssl" in rendered["nginx.conf"]
    with pytest.raises(ValueError):
        renderer.render({}, ROOT / "deploy")
    config["APP_ROOT"] = "/srv/example\nExecStart=unexpected"
    with pytest.raises(ValueError):
        renderer.render(config, ROOT / "deploy")


def test_pre_push_checks_intermediate_commits_and_preserves_hooks(tmp_path):
    remote = tmp_path / "remote.git"
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "Synthetic contributor",
           "GIT_AUTHOR_EMAIL": "fixture@users.noreply.github.com",
           "GIT_COMMITTER_NAME": "Synthetic contributor",
           "GIT_COMMITTER_EMAIL": "fixture@users.noreply.github.com"}
    # Ignore machine-specific Git settings when exercising a disposable repository.
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull

    def run(*args, check=True):
        return subprocess.run(args, cwd=repo, env=env, capture_output=True, text=True, check=check)

    run("git", "init", "--bare", str(remote))
    run("git", "init", "-b", "main")
    run("git", "remote", "add", "origin", str(remote))
    scripts = repo / "scripts"
    scripts.mkdir()
    for name in ("check_sensitive.py", "install_security_hook.py"):
        shutil.copyfile(ROOT / "scripts" / name, scripts / name)
    prior = repo / ".git/hooks/pre-push"
    original = "#!/bin/sh\nprintf checked > .git/prior-hook-ran\n"
    prior.write_text(original)
    prior.chmod(0o700)
    other = repo / ".git/hooks/post-commit"
    other.write_text("#!/bin/sh\nexit 0\n")
    other.chmod(0o700)
    run(sys.executable, "scripts/install_security_hook.py")
    run(sys.executable, "scripts/install_security_hook.py")
    assert prior.read_text() == original
    assert (repo / ".git/lifegit-security-hooks/post-commit").is_symlink()
    run("git", "add", ".")
    run("git", "commit", "-m", "Synthetic safe baseline")
    run("git", "push", "origin", "main")
    assert (repo / ".git/prior-hook-ran").read_text() == "checked"
    published = run("git", "rev-parse", "HEAD").stdout.strip()
    token = "ghp_" + "B" * 36
    (repo / "notes.txt").write_text(token)
    run("git", "add", ".")
    run("git", "commit", "-m", "Synthetic intermediate fixture")
    (repo / "notes.txt").unlink()
    run("git", "add", "-u")
    run("git", "commit", "-m", "Remove synthetic fixture")
    result = run("git", "push", "origin", "main", check=False)
    assert result.returncode != 0
    assert "credential-shaped value" in result.stderr
    assert token not in result.stderr
    assert run("git", "ls-remote", "origin", "refs/heads/main").stdout.startswith(published)
    # A new branch must also inspect the sensitive intermediate ancestor.
    result = run("git", "push", "origin", "HEAD:refs/heads/review", check=False)
    assert result.returncode != 0
    assert "credential-shaped value" in result.stderr
    assert not run("git", "ls-remote", "origin", "refs/heads/review").stdout
