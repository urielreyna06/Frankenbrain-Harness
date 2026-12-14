"""failure_signature and cross-session grouping (harvest tracely-ai IP-2)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src import retry_episodes
from src.retry_episodes import failure_signature, group_by_signature


def test_same_signature_when_only_path_and_number_differ() -> None:
    a = r"Exit code 1: cannot open C:\Users\ana\proj\src\a.py at line 12 (took 3.5s)"
    b = "Exit code 1: cannot open /home/bob/other/lib/z.py at line 977 (took 41.2s)"
    assert failure_signature(a) == failure_signature(b)


def test_same_signature_when_only_hash_id_and_timestamp_differ() -> None:
    a = "2026-12-01T10:22:33Z commit 9f8e7d6c5b4a failed for toolu_01ABCdef23456"
    b = "2026-12-04 08:01:02 commit 1a2b3c4d5e6f failed for toolu_09ZYXwv98765"
    assert failure_signature(a) == failure_signature(b)


def test_uuid_is_masked() -> None:
    a = "session 123e4567-e89b-12d3-a456-426614174000 not found"
    b = "session 00000000-0000-4000-8000-000000000001 not found"
    assert failure_signature(a) == failure_signature(b)


def test_different_failures_have_different_signatures() -> None:
    a = "Permission denied writing C:\\x\\y.txt"
    b = "Command timed out after 2m 0s"
    assert failure_signature(a) != failure_signature(b)
    assert failure_signature("helpful") != failure_signature("not helpful")


def test_signature_is_deterministic_and_idempotent() -> None:
    text = "Exit code 127 /usr/bin/foo: not found"
    sig = failure_signature(text)
    assert sig == failure_signature(text)
    assert failure_signature(sig) == sig


def test_group_counts_occurrences_and_sessions() -> None:
    items = [
        ("s1", "Exit code 2: no such file /a/b/c.py line 3"),
        ("s1", "Exit code 2: no such file /d/e/f.py line 9"),
        ("s2", "Exit code 2: no such file /g/h/i.py line 5"),
        ("s3", "Command timed out after 2m 0s"),
        ("s3", ""),
    ]
    groups, unanalysable = group_by_signature(items)
    assert unanalysable == 1
    assert len(groups) == 2
    top = groups[0]
    assert (top.count, top.sessions) == (3, ["s1", "s2"])
    assert groups[1].count == 1


def test_group_order_is_deterministic() -> None:
    items = [("s1", "beta failure"), ("s2", "alpha failure")]
    forward = group_by_signature(items)
    backward = group_by_signature(items[::-1])
    assert forward == backward


def test_cli_group_flag_reads_transcripts_and_inbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "transcripts"
    root.mkdir()
    for session, path in (("sessA", "/x/one.py"), ("sessB", "/y/two.py")):
        records = [
            {
                "timestamp": "2026-12-01T10:00:00Z",
                "message": {
                    "content": [
                        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}
                    ]
                },
            },
            {
                "timestamp": "2026-12-01T10:00:01Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "t1",
                            "is_error": True,
                            "content": f"Exit code 1: cannot read {path} line 4",
                        }
                    ]
                },
            },
        ]
        (root / f"{session}.jsonl").write_text(
            "\n".join(json.dumps(r) for r in records), encoding="utf-8"
        )
    state = tmp_path / "state"
    state.mkdir()
    candidate = {
        "session_id": "sessC",
        "cita": "Exit code 1: cannot read /z/three.py line 8",
    }
    (state / "learning-inbox.jsonl").write_text(
        json.dumps(candidate) + "\n", encoding="utf-8"
    )
    monkeypatch.setenv("FBK_STATE_DIR", str(state))

    retry_episodes.main(["--transcripts", str(root), "--group"])

    out = capsys.readouterr().out
    assert "3x in 3 session(s): exit code <n>: cannot read <path> line <n>" in out
    assert "1 recur" in out
