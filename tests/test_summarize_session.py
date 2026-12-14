"""Tests for the session summariser (src/summarize_session.py)."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest

from src.summarize_session import (
    extract_facts,
    summarize_session,
    summarize_transcript,
)


def _user(content) -> dict:
    return {
        "type": "user",
        "timestamp": "2026-05-31T12:00:00.000Z",
        "message": {"role": "user", "content": content},
    }


def _assistant(blocks) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": blocks}}


def _tool_use(name: str, **inp) -> dict:
    return {"type": "tool_use", "name": name, "input": inp}


# --------------------------------------------------------------------------- #
# extract_facts — human-turn detection
# --------------------------------------------------------------------------- #
def test_extract_tasks_from_string_user_turn():
    facts = extract_facts([_user("Build the summariser\nwith care")])
    assert facts["tasks"] == ["Build the summariser"]
    assert facts["stats"]["user_messages"] == 1


def test_extract_tasks_from_text_block_user_turn():
    rec = _user([{"type": "text", "text": "  First line  \nsecond"}])
    assert extract_facts([rec])["tasks"] == ["First line"]


def test_pure_tool_result_user_turn_is_not_a_human_turn():
    rec = _user([{"type": "tool_result", "content": "ok"}])
    facts = extract_facts([rec])
    assert facts["tasks"] == []
    assert facts["stats"]["user_messages"] == 0


def test_task_order_preserved():
    facts = extract_facts([_user("one"), _assistant([]), _user("two")])
    assert facts["tasks"] == ["one", "two"]


def test_first_nonempty_line_used_for_task():
    facts = extract_facts([_user("\n\n   \nreal prompt\nmore")])
    assert facts["tasks"] == ["real prompt"]


# --------------------------------------------------------------------------- #
# extract_facts — files / tools / stats
# --------------------------------------------------------------------------- #
def test_files_modified_deduped_and_sorted():
    rec = _assistant(
        [
            _tool_use("Edit", file_path="/b.py"),
            _tool_use("Write", file_path="/a.py"),
            _tool_use("Edit", file_path="/b.py"),
            _tool_use("NotebookEdit", notebook_path="/n.ipynb"),
            _tool_use("MultiEdit", file_path="/c.py"),
        ]
    )
    assert extract_facts([rec])["files_modified"] == [
        "/a.py",
        "/b.py",
        "/c.py",
        "/n.ipynb",
    ]


def test_non_file_tools_do_not_contribute_files():
    rec = _assistant(
        [_tool_use("Bash", command="ls"), _tool_use("Read", file_path="/x")]
    )
    assert extract_facts([rec])["files_modified"] == []


def test_tools_used_unique_and_sorted():
    rec = _assistant(
        [
            _tool_use("Write", file_path="/a"),
            _tool_use("Bash", command="ls"),
            _tool_use("Write", file_path="/b"),
        ]
    )
    assert extract_facts([rec])["tools_used"] == ["Bash", "Write"]


def test_stats_counts():
    records = [
        _user("prompt"),
        _assistant([_tool_use("Bash", command="ls"), {"type": "text", "text": "ok"}]),
        _assistant([_tool_use("Write", file_path="/a")]),
        _user([{"type": "tool_result", "content": "x"}]),  # not a human turn
    ]
    assert extract_facts(records)["stats"] == {
        "user_messages": 1,
        "assistant_messages": 2,
        "tool_calls": 2,
    }


# --------------------------------------------------------------------------- #
# extract_facts — date + tolerance
# --------------------------------------------------------------------------- #
def test_date_from_first_parseable_timestamp():
    records = [
        {"type": "mode", "timestamp": "2026-05-31T09:00:00.000Z"},
        _user("hi"),
    ]
    assert extract_facts(records)["date"] == "2026-05-31"


def test_date_none_when_no_parseable_timestamp():
    records = [{"type": "user", "message": {"content": "hi"}}]
    assert extract_facts(records)["date"] is None


def test_tolerant_of_missing_and_malformed_records():
    records = [
        "not a dict",
        {"type": "user"},  # no message
        {"type": "user", "message": {"content": [{"bogus": 1}, 42]}},
        {"type": "assistant", "message": {"content": "not-a-list"}},
        _user("real"),
    ]
    facts = extract_facts(records)
    assert facts["tasks"] == ["real"]
    assert facts["files_modified"] == []


def test_unknown_line_types_ignored():
    records = [
        {"type": "attachment", "message": {"content": "ignored"}},
        {"type": "summary", "summary": "ignored"},
        _user("kept"),
    ]
    assert extract_facts(records)["tasks"] == ["kept"]


# --------------------------------------------------------------------------- #
# summarize_transcript — rendering
# --------------------------------------------------------------------------- #
def test_render_is_deterministic():
    records = [_user("a"), _assistant([_tool_use("Write", file_path="/f")])]
    assert summarize_transcript(records) == summarize_transcript(records)


def test_render_has_canonical_frontmatter():
    out = summarize_transcript([_user("a")])
    assert out.startswith("---\n")
    assert "title: " in out
    assert "type: " in out
    assert "tags: " in out


def test_render_sections_and_content():
    records = [_user("do thing"), _assistant([_tool_use("Write", file_path="/f.py")])]
    out = summarize_transcript(records)
    assert "## Tasks" in out
    assert "- do thing" in out
    assert "## Files Modified" in out
    assert "- /f.py" in out
    assert "## Tools Used" in out
    assert "Write" in out
    assert "## Stats" in out


def test_render_empty_sections_say_none():
    out = summarize_transcript([])
    assert "_none_" in out
    assert "- User messages: 0" in out


# --------------------------------------------------------------------------- #
# summarize_session — IO
# --------------------------------------------------------------------------- #
def _write_jsonl(path: Path, records: list) -> Path:
    lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_session_writes_into_checkpoints_using_transcript_date(tmp_path: Path):
    transcript = _write_jsonl(tmp_path / "t.jsonl", [_user("hello")])
    rel = summarize_session(transcript, tmp_path)
    assert rel == "20_Checkpoints/2026-05-31_session-summary.md"
    assert "- hello" in (tmp_path / rel).read_text(encoding="utf-8")


def test_session_honors_explicit_slug_and_date(tmp_path: Path):
    transcript = _write_jsonl(tmp_path / "t.jsonl", [_user("hi")])
    rel = summarize_session(
        transcript, tmp_path, slug="My Run", date=datetime.date(2026, 1, 2)
    )
    assert rel == "20_Checkpoints/2026-01-02_my-run.md"


def test_session_defaults_date_to_today_when_no_timestamp(tmp_path: Path):
    transcript = _write_jsonl(
        tmp_path / "t.jsonl", [{"type": "user", "message": {"content": "hi"}}]
    )
    rel = summarize_session(transcript, tmp_path)
    today = datetime.date.today().isoformat()
    assert rel == f"20_Checkpoints/{today}_session-summary.md"


def test_session_skips_blank_and_malformed_lines(tmp_path: Path):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        "\n" + json.dumps(_user("good")) + "\n{ not json\n", encoding="utf-8"
    )
    rel = summarize_session(transcript, tmp_path)
    assert "- good" in (tmp_path / rel).read_text(encoding="utf-8")


def test_session_no_clobber_then_force(tmp_path: Path):
    transcript = _write_jsonl(tmp_path / "t.jsonl", [_user("hi")])
    summarize_session(transcript, tmp_path)
    with pytest.raises(FileExistsError):
        summarize_session(transcript, tmp_path)
    rel = summarize_session(transcript, tmp_path, force=True)
    assert (tmp_path / rel).exists()


def test_session_missing_transcript_raises(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        summarize_session(tmp_path / "nope.jsonl", tmp_path)


def test_session_empty_slug_raises(tmp_path: Path):
    transcript = _write_jsonl(tmp_path / "t.jsonl", [_user("hi")])
    with pytest.raises(ValueError):
        summarize_session(transcript, tmp_path, slug="!!!")
