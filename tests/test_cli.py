import json

import pytest

from lifegit.cli import main


def test_owner_cli_flow(tmp_path, monkeypatch, capsys):
    path = tmp_path / "cli.db"
    monkeypatch.setattr("getpass.getpass", lambda _: "fictional-cli-key")

    def run(*args):
        monkeypatch.setattr("sys.argv", ["lifegit", "--db", str(path), *args])
        main()
        return json.loads(capsys.readouterr().out)

    assert run("init")["initialized"]
    topic = run("topic", "虚构恢复期", "--policy", "local-owner")["topic_id"]
    payload = tmp_path / "proposal.json"
    payload.write_text(json.dumps(dict(topic_id=topic, kind="observation", content="虚构观察",
        valid_from="2026-04-07", author="owner", request_id="cli-one",
        source_type="self_report", source_quote="虚构原文")), encoding="utf-8")
    revision = run("propose", str(payload))["revision_id"]
    assert run("timeline", topic) == []
    run("decide", revision, "--action", "approve")
    rows = run("timeline", topic)
    assert len(rows) == 1
    assert run("history", rows[0]["record_id"])[0]["status"] == "approved"


def test_init_confirmation_does_not_create_file(tmp_path, monkeypatch):
    path = tmp_path / "not-created.db"
    secrets = iter(["first", "second"])
    monkeypatch.setattr("getpass.getpass", lambda _: next(secrets))
    monkeypatch.setattr("sys.argv", ["lifegit", "--db", str(path), "init"])
    with pytest.raises(SystemExit):
        main()
    assert not path.exists()
