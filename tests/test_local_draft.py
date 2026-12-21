"""Tests for src.local_draft -- no real network (urlopen is mocked)."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from src import local_draft as ld

DIFF = "diff --git a/x.py b/x.py\n+print('hi')\n"
GOOD_COMMIT = "feat: add greeting printer"
GOOD_PR = "## Summary\n- adds greeting\n\n## Test plan\n- [ ] run it\n"


class FakeResp:
    def __init__(self, text: str):
        self._body = json.dumps({"response": text}).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def calls(monkeypatch):
    """Install a scripted urlopen; returns (queue, recorded payloads)."""
    queue: list = []
    payloads: list = []

    def fake(req, timeout=None):
        payloads.append(json.loads(req.data.decode()))
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return FakeResp(item)

    monkeypatch.setattr(ld.urllib.request, "urlopen", fake)
    return queue, payloads


def _run(argv, stdin_text=DIFF):
    return ld.main(argv, stdin=io.StringIO(stdin_text))


def test_commit_valid_first_try(calls, capsys):
    queue, payloads = calls
    queue.append(GOOD_COMMIT + "\n")
    assert _run(["commit"]) == 0
    assert capsys.readouterr().out.strip() == GOOD_COMMIT
    p = payloads[0]
    assert p["stream"] is False and p["think"] is False
    assert p["options"]["num_ctx"] == 4096
    assert p["options"]["temperature"] <= 0.3
    assert "print('hi')" in p["prompt"]


def test_think_block_is_stripped(calls, capsys):
    queue, _ = calls
    queue.append("<think>\nhmm\n</think>\n" + GOOD_COMMIT)
    assert _run(["commit"]) == 0
    assert capsys.readouterr().out.strip() == GOOD_COMMIT


def test_invalid_then_retry_succeeds_with_stricter_prompt(calls, capsys):
    queue, payloads = calls
    queue += ["Added a thing.", GOOD_COMMIT]
    assert _run(["commit"]) == 0
    assert len(payloads) == 2
    assert payloads[1]["prompt"] != payloads[0]["prompt"]
    assert "STRICT" in payloads[1]["prompt"]


def test_invalid_twice_exits_3_with_fallback(calls, capsys):
    queue, payloads = calls
    queue += ["nope", "still nope"]
    assert _run(["commit"]) == 3
    cap = capsys.readouterr()
    assert "fallback: use cloud model" in cap.err
    assert cap.out == ""
    assert len(payloads) == 2


def test_commit_subject_validation():
    assert not ld.validate("commit", "feat: " + "x" * 80)
    assert ld.validate("commit", "fix(api)!: ok\n\nbody")
    assert not ld.validate("commit", "wip: nope")


def test_pr_requires_sections(calls, capsys):
    queue, _ = calls
    queue.append(GOOD_PR)
    assert _run(["pr"]) == 0
    assert "## Test plan" in capsys.readouterr().out
    assert not ld.validate("pr", "## Summary\nonly")


@pytest.mark.parametrize("kind", ["changelog", "summary"])
def test_free_kinds_nonempty_and_bounded(kind, calls, capsys):
    queue, _ = calls
    queue.append("- Added greeting printer")
    assert _run([kind]) == 0
    assert "greeting" in capsys.readouterr().out
    assert not ld.validate(kind, "   ")
    assert not ld.validate(kind, "x" * 5000)


def test_non_qwen3_model_omits_think_flag(calls):
    queue, payloads = calls
    queue.append(GOOD_COMMIT)
    assert _run(["commit", "--model", "qwen2.5-coder:3b"]) == 0
    assert "think" not in payloads[0]


def test_truncation_warns_on_stderr(calls, capsys):
    queue, payloads = calls
    queue.append(GOOD_COMMIT)
    big = "+line\n" * 5000
    assert _run(["commit"], stdin_text=big) == 0
    assert "truncated" in capsys.readouterr().err
    assert len(payloads[0]["prompt"]) < ld.MAX_DIFF_CHARS + 2000


def test_truncate_helper_noop_when_small():
    assert ld.truncate("abc", 10) == ("abc", False)


def test_redaction_removes_secrets(calls):
    queue, payloads = calls
    queue.append(GOOD_COMMIT)
    secret_diff = (
        "+API_KEY=sk-abcdefghijklmnopqrstuvwxyz123456\n"  # secrets-gate: allow
        "+password = hunter2\n"
        "+token: ghp_abcdefghijklmnopqrstuvwxyz0123456789\n"  # secrets-gate: allow
        "+aws AKIAABCDEFGHIJKLMNOP\n"  # secrets-gate: allow
        "+Authorization: Bearer abc.def.ghi\n"
        "+x = 1\n"
    )
    assert _run(["commit"], stdin_text=secret_diff) == 0
    prompt = payloads[0]["prompt"]
    for leaked in ("sk-abc", "hunter2", "ghp_abc", "AKIAABC", "abc.def.ghi"):
        assert leaked not in prompt
    assert "+x = 1" in prompt
    assert "[REDACTED]" in prompt


def test_unreachable_exits_2(calls, capsys):
    queue, _ = calls
    queue.append(urllib.error.URLError("refused"))
    assert _run(["commit"]) == 2
    assert "unreachable" in capsys.readouterr().err


def test_empty_input_exits_1(calls):
    assert _run(["commit"], stdin_text="  \n") == 1


def test_diff_file_and_out_file(calls, tmp_path, capsys):
    queue, _ = calls
    queue.append(GOOD_COMMIT)
    src = tmp_path / "d.diff"
    src.write_text(DIFF)
    out = tmp_path / "msg.txt"
    assert ld.main(["commit", "--diff-file", str(src), "--out", str(out)]) == 0
    assert out.read_text().strip() == GOOD_COMMIT
    assert capsys.readouterr().out == ""


def test_host_from_env(monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "10.0.0.5:9999")
    assert ld.generate_url() == "http://10.0.0.5:9999/api/generate"
    monkeypatch.delenv("OLLAMA_HOST")
    assert ld.generate_url() == "http://localhost:11434/api/generate"
