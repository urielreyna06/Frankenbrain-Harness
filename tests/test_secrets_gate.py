"""Tests for src/secrets_gate.py."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.secrets_gate import (
    MAX_BYTES,
    VERDICT_BLOCKED,
    VERDICT_CLEAN,
    VERDICT_ERROR,
    Finding,
    compute_verdict,
    format_json_report,
    format_report,
    main,
    scan_paths,
    scan_text,
    staged_paths,
    tracked_paths,
)

# Fake keys shaped like the real thing. Never live credentials.
#
# These are the only strings in the repo the gate is allowed to skip, and the
# marker is why the gate does not flag its own fixtures. Each one is scoped to
# a single line so the exemption stays visible in review.
FAKE_OPENAI = "sk-proj-A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0"  # secrets-gate: allow
FAKE_GITHUB = "ghp_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"  # secrets-gate: allow
# Not AWS's documented "AKIAIOSFODNN7EXAMPLE": that string contains the word
# EXAMPLE and the placeholder filter drops it, correctly. This one is shaped
# like a real key id without being one.
FAKE_AWS = "AKIA5TQ2XJ7VBN4KDPWZ"  # secrets-gate: allow
FAKE_GITHUB_PAT = "github_pat_11A1b2C3d4E5f6G7h8I9j0_K1l2M3n4O5p6Q7r8S9t0U1v2W3x4"  # secrets-gate: allow
FAKE_AWS_TEMP = "ASIA5TQ2XJ7VBN4KDPWZ"  # secrets-gate: allow


# --- detection ------------------------------------------------------------


def test_detects_openai_style_key():
    # Arrange
    text = f'OPENROUTER_API_KEY = "{FAKE_OPENAI}"\n'

    # Act
    findings = scan_text(text, "src/client.py")

    # Assert
    assert [f.kind for f in findings] == ["openai-key"]


def test_detects_github_token():
    findings = scan_text(f"token: {FAKE_GITHUB}\n", "ci.yml")

    assert any(f.kind == "github-token" for f in findings)


def test_detects_aws_access_key_id():
    findings = scan_text(f"aws_access_key_id={FAKE_AWS}\n", "conf.ini")

    assert any(f.kind == "aws-access-key-id" for f in findings)


def test_detects_github_fine_grained_pat():
    findings = scan_text(f"GH_TOKEN={FAKE_GITHUB_PAT}\n", ".envrc")

    assert any(f.kind == "github-token" for f in findings)


def test_detects_aws_temporary_access_key_id():
    findings = scan_text(f"aws_access_key_id={FAKE_AWS_TEMP}\n", "conf.ini")

    assert any(f.kind == "aws-access-key-id" for f in findings)


def test_detects_private_key_header():
    header = "-----BEGIN RSA PRIVATE KEY-----"  # secrets-gate: allow
    findings = scan_text(header + "\n", "id_rsa")

    assert any(f.kind == "private-key" for f in findings)


def test_detects_generic_secret_assignment():
    line = 'password = "hunter2hunter2hunter2"'  # secrets-gate: allow
    findings = scan_text(line + "\n", "app.py")

    assert any(f.kind == "generic-secret" for f in findings)


def test_returns_empty_for_prose_without_secrets():
    text = "Este documento explica como rotar una API key sin exponerla.\n"

    assert scan_text(text, "docs/GUIDE.md") == []


def test_ignores_placeholder_values():
    # Arrange -- .env.example files legitimately carry these shapes.
    text = (
        'API_KEY = "REPLACE_ME"\n'
        'TOKEN = "<your-token-here>"\n'
        'SECRET = "xxxxxxxxxxxxxxxxxxxx"\n'
        'PASSWORD = "changeme"\n'
    )

    # Act
    findings = scan_text(text, ".env.example")

    # Assert
    assert findings == []


def test_reports_the_line_number_of_each_finding():
    text = f"clean line\nanother clean line\nkey = '{FAKE_OPENAI}'\n"

    findings = scan_text(text, "src/a.py")

    assert [f.line for f in findings] == [3]


def test_reports_each_offending_line_separately():
    text = f"a = '{FAKE_OPENAI}'\nb = '{FAKE_GITHUB}'\n"

    findings = scan_text(text, "src/a.py")

    assert [f.line for f in findings] == [1, 2]


# --- inline exemption -----------------------------------------------------


def test_respects_an_inline_allow_marker():
    """A gate with no escape hatch gets disabled wholesale the first time it
    fires on a fixture. The marker keeps each exemption visible in review."""
    # Arrange
    text = f"key = '{FAKE_OPENAI}'  # secrets-gate: allow\n"

    # Act
    findings = scan_text(text, "tests/fixtures.py")

    # Assert
    assert findings == []


def test_allow_marker_exempts_only_its_own_line():
    text = f"a = '{FAKE_OPENAI}'  # secrets-gate: allow\n" f"b = '{FAKE_GITHUB}'\n"

    findings = scan_text(text, "tests/fixtures.py")

    assert [f.line for f in findings] == [2]


# --- the value must never leak -------------------------------------------


def test_finding_carries_no_secret_value():
    """The dataclass has no value field, so leaking is structurally impossible."""
    findings = scan_text(f"k='{FAKE_OPENAI}'\n", "src/a.py")

    assert not hasattr(findings[0], "value")


def test_report_never_contains_the_secret_value():
    # Arrange
    findings = scan_text(f"k='{FAKE_OPENAI}'\n", "src/a.py")

    # Act
    report = format_report(findings)

    # Assert
    assert FAKE_OPENAI not in report
    assert "src/a.py" in report
    assert "openai-key" in report


def test_report_states_path_line_and_kind():
    findings = [Finding(path="docs/x.md", line=7, kind="github-token")]

    report = format_report(findings)

    assert "docs/x.md" in report and "7" in report and "github-token" in report


def test_report_is_explicit_when_there_are_no_findings():
    assert "0" in format_report([])


# --- docs/ must be covered ------------------------------------------------


def test_scans_files_under_docs(tmp_path: Path):
    """The upstream Lite gate excluded docs/. Ours must not."""
    # Arrange
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "notes.md").write_text(f"leaked: {FAKE_GITHUB}\n", encoding="utf-8")

    # Act
    findings = scan_paths([Path("docs/notes.md")], root=tmp_path)

    # Assert
    assert [f.path for f in findings] == ["docs/notes.md"]


def test_scan_paths_skips_missing_and_binary_files(tmp_path: Path):
    (tmp_path / "bin.dat").write_bytes(b"\x00\x01\x02\xff")

    findings = scan_paths([Path("bin.dat"), Path("does-not-exist.py")], root=tmp_path)

    assert findings == []


# --- git integration ------------------------------------------------------


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _init_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@t.t")
    _git(tmp_path, "config", "user.name", "t")
    return tmp_path


def test_tracked_paths_lists_committed_files(tmp_path: Path):
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("clean\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-qm", "x")

    assert Path("a.py") in tracked_paths(repo)


def test_staged_paths_lists_only_staged_files(tmp_path: Path):
    repo = _init_repo(tmp_path)
    (repo / "committed.py").write_text("clean\n", encoding="utf-8")
    _git(repo, "add", "committed.py")
    _git(repo, "commit", "-qm", "x")
    (repo / "new.py").write_text("clean\n", encoding="utf-8")
    _git(repo, "add", "new.py")

    staged = staged_paths(repo)

    assert Path("new.py") in staged and Path("committed.py") not in staged


# --- the gate scans the index, not the working tree -----------------------


def test_staged_mode_scans_the_staged_blob_not_the_working_tree(tmp_path: Path):
    """A secret staged but removed from the working tree must still be caught."""
    repo = _init_repo(tmp_path)
    (repo / "leak.py").write_text("clean\n", encoding="utf-8")
    _git(repo, "add", "leak.py")
    _git(repo, "commit", "-qm", "x")
    (repo / "leak.py").write_text(f"k='{FAKE_OPENAI}'\n", encoding="utf-8")
    _git(repo, "add", "leak.py")
    (repo / "leak.py").write_text("clean\n", encoding="utf-8")

    code = main(["--staged", "--root", str(repo)])

    assert code != 0


def test_staged_mode_ignores_working_tree_changes_not_staged(tmp_path: Path):
    """A secret only in the working tree is not staged and must not fail --staged."""
    repo = _init_repo(tmp_path)
    (repo / "ok.py").write_text("clean\n", encoding="utf-8")
    _git(repo, "add", "ok.py")
    _git(repo, "commit", "-qm", "x")
    (repo / "ok.py").write_text(f"k='{FAKE_OPENAI}'\n", encoding="utf-8")

    assert main(["--staged", "--root", str(repo)]) == 0


def test_staged_mode_ignores_staged_deletions(tmp_path: Path):
    """A staged deletion has no staged content to scan."""
    repo = _init_repo(tmp_path)
    (repo / "gone.py").write_text(f"k='{FAKE_OPENAI}'\n", encoding="utf-8")
    _git(repo, "add", "gone.py")
    _git(repo, "commit", "-qm", "x")
    _git(repo, "rm", "-q", "gone.py")

    assert main(["--staged", "--root", str(repo)]) == 0


@pytest.mark.parametrize(
    "filename",
    [
        "my notes v1 [draft].md",
        pytest.param(
            "my notes: v1.md",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="Windows forbids colons in filenames (NTFS alternate data stream syntax)",
            ),
        ),
    ],
)
def test_staged_mode_handles_special_file_names(tmp_path: Path, filename: str):
    """Paths with spaces and colons are scanned via their index blob."""
    repo = _init_repo(tmp_path)
    weird = repo / "docs" / filename
    weird.parent.mkdir()
    weird.write_text("clean\n", encoding="utf-8")
    _git(repo, "add", f"docs/{filename}")
    _git(repo, "commit", "-qm", "x")
    weird.write_text(f"k='{FAKE_GITHUB}'\n", encoding="utf-8")
    _git(repo, "add", f"docs/{filename}")
    weird.write_text("clean\n", encoding="utf-8")

    code = main(["--staged", "--root", str(repo)])

    assert code != 0


# --- coverage: skipped files are declared, never silent -------------------


def test_report_declares_oversize_files(tmp_path: Path, capsys):
    repo = _init_repo(tmp_path)
    (repo / "big.txt").write_bytes(b"x" * (MAX_BYTES + 1))
    _git(repo, "add", "big.txt")
    _git(repo, "commit", "-qm", "x")

    code = main(["--tracked", "--root", str(repo)])

    assert code != 0
    out = capsys.readouterr().out
    assert "big.txt" in out and "oversize" in out


def test_report_declares_binary_files(tmp_path: Path, capsys):
    repo = _init_repo(tmp_path)
    (repo / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")
    _git(repo, "add", "img.png")
    _git(repo, "commit", "-qm", "x")

    code = main(["--tracked", "--root", str(repo)])

    assert code != 0
    out = capsys.readouterr().out
    assert "img.png" in out and "binary" in out


def test_report_never_claims_clean_when_files_were_skipped(tmp_path: Path, capsys):
    repo = _init_repo(tmp_path)
    (repo / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")
    _git(repo, "add", "img.png")
    _git(repo, "commit", "-qm", "x")

    main(["--tracked", "--root", str(repo)])
    out = capsys.readouterr().out

    assert "0 findings" in out
    assert "not scanned" in out


# --- CLI ------------------------------------------------------------------


def test_main_exits_nonzero_when_a_secret_is_tracked(tmp_path: Path, capsys):
    repo = _init_repo(tmp_path)
    (repo / "leak.py").write_text(f"k='{FAKE_OPENAI}'\n", encoding="utf-8")
    _git(repo, "add", "leak.py")
    _git(repo, "commit", "-qm", "x")

    code = main(["--tracked", "--root", str(repo)])

    assert code != 0
    assert FAKE_OPENAI not in capsys.readouterr().out


def test_main_exits_zero_on_a_clean_tree(tmp_path: Path):
    repo = _init_repo(tmp_path)
    (repo / "ok.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "ok.py")
    _git(repo, "commit", "-qm", "x")

    assert main(["--tracked", "--root", str(repo)]) == 0


# --- explicit verdicts, binary resilience, and --json output --------------


def test_binary_png_header_and_nul_bytes_skipped_cleanly(tmp_path: Path):
    (tmp_path / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    (tmp_path / "has_nul.txt").write_bytes(b"prefix\x00suffix")

    findings = scan_paths([Path("img.png"), Path("has_nul.txt")], root=tmp_path)

    assert findings == []
    assert compute_verdict(findings) == VERDICT_CLEAN
    payload = json.loads(format_json_report(findings))
    assert payload == {
        "verdict": VERDICT_CLEAN,
        "findings_count": 0,
        "findings": [],
    }


def test_git_mode_skips_utf8_blob_containing_nul_byte_as_binary(tmp_path: Path, capsys):
    repo = _init_repo(tmp_path)
    (repo / "has_nul.bin").write_bytes(b"ascii-prefix\x00ascii-suffix")
    _git(repo, "add", "has_nul.bin")
    _git(repo, "commit", "-qm", "x")

    code = main(["--tracked", "--root", str(repo)])

    assert code == 1
    out = capsys.readouterr().out
    assert "has_nul.bin" in out and "binary" in out


def test_main_json_output_on_clean_scan(tmp_path: Path, capsys):
    repo = _init_repo(tmp_path)
    (repo / "ok.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "ok.py")
    _git(repo, "commit", "-qm", "x")

    code = main(["--tracked", "--root", str(repo), "--json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "verdict": VERDICT_CLEAN,
        "findings_count": 0,
        "findings": [],
    }


def test_main_json_output_on_blocked_scan_never_leaks_secret(tmp_path: Path, capsys):
    repo = _init_repo(tmp_path)
    synthetic_secret = "sk-" + "proj-" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4"
    (repo / "leak.py").write_text(f"k = '{synthetic_secret}'\n", encoding="utf-8")
    _git(repo, "add", "leak.py")
    _git(repo, "commit", "-qm", "x")

    code = main(["--tracked", "--root", str(repo), "--json"])

    raw_out = capsys.readouterr().out
    assert code == 1
    assert synthetic_secret not in raw_out
    payload = json.loads(raw_out)
    assert payload == {
        "verdict": VERDICT_BLOCKED,
        "findings_count": 1,
        "findings": [{"file": "leak.py", "line": 1, "rule": "openai-key"}],
    }


def test_main_json_output_on_non_git_root_returns_error(tmp_path: Path, capsys):
    code = main(["--tracked", "--root", str(tmp_path), "--json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] == VERDICT_ERROR
    assert payload["findings_count"] == 0
    assert payload["findings"] == []
    assert "error" in payload
