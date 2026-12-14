"""Read-only, incremental learning signal collection."""

import json
from datetime import datetime, timezone
from pathlib import Path

from src import learn_collect

STAMP = "2026-11-28T12:00:00Z"


def _line(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value) + "\n", encoding="utf-8")


def test_all_file_collectors_and_checkpoint_sections(tmp_path):
    home = tmp_path / "home"
    state = tmp_path / "state"
    vault = tmp_path / "vault"
    _line(
        home
        / ".gemini/antigravity-cli/brain/a/.system_generated/logs/transcript.jsonl",
        {"timestamp": STAMP, "message": "antigravity failure"},
    )
    _line(
        home / ".codex/sessions/2026/a.jsonl",
        {"timestamp": STAMP, "payload": {"content": "codex correction"}},
    )
    _line(
        home / ".claude/projects/p/a.jsonl",
        {"timestamp": STAMP, "message": {"content": "claude retry"}},
    )
    _line(state / "events.jsonl", {"timestamp": STAMP, "event": "bridge_error"})
    checkpoint = vault / "20_Checkpoints/a.md"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_text(
        "## Other\n- ignore\n## What should not be repeated\n- bad retry\n"
        "## Remaining\n- finish test\n## Done\n- ignore\n",
        encoding="utf-8",
    )
    signals = learn_collect.collect_signals(
        repo=tmp_path, vault=vault, home=home, state_dir=state
    )
    assert {item["source"] for item in signals} == {
        "antigravity",
        "codex",
        "claude",
        "checkpoint",
        "bridge_event",
    }
    assert {item["snippet"] for item in signals if item["source"] == "checkpoint"} == {
        "bad retry",
        "finish test",
    }


def test_git_fix_revert_and_repeated_edits(tmp_path, monkeypatch):
    calls = []

    class Result:
        returncode = 0
        stdout = (
            "\x1e2026-11-28T12:00:00Z\x1ffix: broken path\x1ffile.py\n"
            "\x1e2026-11-28T13:00:00Z\x1frevert change\x1ffile.py\n"
            "\x1e2026-11-28T14:00:00Z\x1fdocs: update\x1ffile.py\n"
        )

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return Result()

    monkeypatch.setattr(learn_collect.subprocess, "run", fake_run)
    signals = learn_collect.collect_git(tmp_path, None)
    assert len(signals) == 3
    assert any("repeated edit" in item["snippet"] for item in signals)
    assert calls[0][0][:3] == ["git", "--no-optional-locks", "log"]
    assert calls[0][1]["shell"] is False


def test_redaction_precedes_truncation():
    token = "ghp_" + "A" * 60
    text = "x" * 275 + token + " and sk-secret"
    result = learn_collect.snippet(text)
    assert len(result) <= 300
    assert token not in result
    assert "ghp_" not in result
    assert "[REDACTED]" in result
    for secret in (
        "github_pat_abc123",
        "sk-abc123",
        "AIzaABC123",
        "xoxb-123-abc",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature",
        "-----BEGIN "
        + "RSA PRIVATE KEY-----\nsecret\n-----END "
        + "RSA PRIVATE KEY-----",
    ):
        assert secret not in learn_collect.snippet(secret)


def test_check_and_watermark_are_incremental(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    state = tmp_path / "state"
    vault = tmp_path / "vault"
    watermark = tmp_path / "watermark.json"
    _line(
        home / ".codex/sessions/a.jsonl",
        {"timestamp": STAMP, "message": "new correction"},
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(learn_collect.Path, "home", lambda: home)
    args = [
        "--check",
        "--repo",
        str(tmp_path),
        "--vault",
        str(vault),
        "--state-dir",
        str(state),
        "--watermark",
        str(watermark),
    ]
    assert learn_collect.main(args) == 0
    output = json.loads(capsys.readouterr().out)
    assert output == {"has_signals": True, "count": 1, "by_source": {"codex": 1}}
    assert not watermark.exists()
    watermark.write_text(json.dumps({"timestamp": STAMP}), encoding="utf-8")
    assert learn_collect.main(args) == 2
    assert json.loads(capsys.readouterr().out)["count"] == 0
    assert json.loads(watermark.read_text(encoding="utf-8")) == {"timestamp": STAMP}


def test_collect_is_bounded_and_update_watermark(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    state = tmp_path / "state"
    path = home / ".codex/sessions/a.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        "".join(
            json.dumps({"timestamp": STAMP, "message": "x" * 500}) + "\n"
            for _ in range(60)
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(learn_collect.Path, "home", lambda: home)
    args = [
        "--collect",
        "--repo",
        str(tmp_path),
        "--vault",
        str(tmp_path / "vault"),
        "--state-dir",
        str(state),
        "--update-watermark",
    ]
    assert learn_collect.main(args) == 0
    output = json.loads(capsys.readouterr().out)
    assert len(output["signals"]) == 50
    assert all(len(item["snippet"]) <= 300 for item in output["signals"])
    saved = json.loads((state / "learn-watermark.json").read_text(encoding="utf-8"))
    assert datetime.fromisoformat(
        saved["timestamp"].replace("Z", "+00:00")
    ) <= datetime.now(timezone.utc)
    assert saved["files"][path.resolve().as_posix()]["offset"] == path.stat().st_size
    saved_text = (state / "learn-watermark.json").read_text(encoding="utf-8")
    check_args = ["--check", *args[1:-1]]
    assert learn_collect.main(check_args) == 2
    capsys.readouterr()
    assert (state / "learn-watermark.json").read_text(encoding="utf-8") == saved_text


def test_legacy_watermark_accepts_updated_at(tmp_path):
    watermark = tmp_path / "watermark.json"
    watermark.write_text(json.dumps({"updated_at": STAMP}), encoding="utf-8")
    assert learn_collect.load_watermark(watermark) == datetime.fromisoformat(
        STAMP.replace("Z", "+00:00")
    )
    assert learn_collect.load_file_cursors(watermark) == {}


def test_jsonl_cursor_skips_unchanged_file_and_reads_only_appended_line(
    tmp_path, monkeypatch
):
    path = tmp_path / "events.jsonl"
    _line(path, {"timestamp": STAMP, "event": "first"})
    calls = []
    original_loads = learn_collect.json.loads

    def counted_loads(value, *args, **kwargs):
        calls.append(value)
        return original_loads(value, *args, **kwargs)

    monkeypatch.setattr(learn_collect.json, "loads", counted_loads)
    first, cursors = learn_collect._collect_jsonl(
        tmp_path, "*.jsonl", "event", None, {}
    )
    assert len(first) == 1
    assert len(calls) == 1
    unchanged, same_cursors = learn_collect._collect_jsonl(
        tmp_path, "*.jsonl", "event", None, cursors
    )
    assert unchanged == []
    assert same_cursors == cursors
    assert len(calls) == 1
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"timestamp": STAMP, "event": "appended"}) + "\n")
    appended, updated = learn_collect._collect_jsonl(
        tmp_path, "*.jsonl", "event", None, cursors
    )
    assert [item["snippet"] for item in appended] == ["appended"]
    assert len(calls) == 2
    assert updated[path.resolve().as_posix()]["offset"] == path.stat().st_size


def test_jsonl_cursor_resets_after_truncation(tmp_path):
    path = tmp_path / "events.jsonl"
    _line(path, {"timestamp": STAMP, "event": "a much longer first event"})
    _, cursors = learn_collect._collect_jsonl(tmp_path, "*.jsonl", "event", None, {})
    _line(path, {"timestamp": STAMP, "event": "new"})
    found, updated = learn_collect._collect_jsonl(
        tmp_path, "*.jsonl", "event", None, cursors
    )
    assert [item["snippet"] for item in found] == ["new"]
    assert updated[path.resolve().as_posix()]["offset"] == path.stat().st_size


def test_jsonl_does_not_redact_records_before_watermark(tmp_path, monkeypatch):
    _line(tmp_path / "events.jsonl", {"timestamp": STAMP, "event": "old"})

    def unexpected_redaction(_value):
        raise AssertionError("old records should not be redacted")

    monkeypatch.setattr(learn_collect, "snippet", unexpected_redaction)
    watermark = datetime.fromisoformat("2026-11-29T00:00:00+00:00")
    found, _ = learn_collect._collect_jsonl(tmp_path, "*.jsonl", "event", watermark, {})
    assert found == []


def test_check_stops_after_first_bridge_event(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    state = tmp_path / "state"
    _line(state / "events.jsonl", {"timestamp": STAMP, "event": "bridge_error"})
    _line(home / ".codex/sessions/a.jsonl", {"timestamp": STAMP, "event": "later"})
    monkeypatch.setattr(learn_collect.Path, "home", lambda: home)
    assert (
        learn_collect.main(
            ["--check", "--repo", str(tmp_path), "--state-dir", str(state)]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        "has_signals": True,
        "count": 1,
        "by_source": {"bridge_event": 1},
    }
