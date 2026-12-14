import json
import subprocess

from src.diff_guard import BLOCKED, CLEAN, analyze_diff, main


def _diff(path: str, body: str) -> str:
    """Wrap hunk body lines in a minimal unified-diff header for ``path``."""
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        "@@ -1,10 +1,10 @@\n"
        f"{body}"
    )


def _rules(findings):
    return [f.rule for f in findings]


def test_empty_diff_is_clean(capsys):
    assert analyze_diff("") == (CLEAN, [])
    assert main(["--diff-text", ""]) == 0
    assert "CLEAN" in capsys.readouterr().out


def test_deleted_test_function_blocks_with_fix(capsys):
    diff = _diff(
        "tests/test_x.py",
        " import pytest\n-def test_edge():\n-    assert f(0) == 0\n",
    )
    verdict, findings = analyze_diff(diff)
    assert verdict == BLOCKED
    assert _rules(findings) == ["deleted-test", "deleted-assert"]
    assert all(f.fix for f in findings)
    assert main(["--diff-text", diff]) == 1
    out = capsys.readouterr().out
    assert "BLOCKED" in out and "fix:" in out


def test_net_assert_removal_blocks():
    diff = _diff(
        "src/pkg/test_util.py",
        "     result = f(2)\n-    assert result == 4\n-    assert result > 0\n"
        "+    assert result == 4\n",
    )
    verdict, findings = analyze_diff(diff)
    assert verdict == BLOCKED
    assert _rules(findings) == ["deleted-assert"]
    assert "-2 +1" in findings[0].detail


def test_assert_removal_with_cleanup_comment_is_clean():
    diff = _diff(
        "tests/test_x.py",
        "-    assert result is not None\n"
        "+    # test-cleanup: covered by the equality check below\n",
    )
    assert analyze_diff(diff) == (CLEAN, [])


def test_rename_keeping_counts_is_clean():
    diff = _diff(
        "tests/test_x.py",
        "-def test_old_name():\n-    assert f(1) == 1\n"
        "+def test_new_name():\n+    assert f(1) == 1\n+    assert f(2) == 2\n",
    )
    assert analyze_diff(diff) == (CLEAN, [])


def test_move_within_file_is_clean():
    diff = _diff(
        "tests/test_x.py",
        "-def test_moved():\n-    assert ok()\n"
        " def test_other():\n     pass\n"
        "+def test_moved():\n+    assert ok()\n",
    )
    assert analyze_diff(diff) == (CLEAN, [])


def test_cross_file_move_is_flagged_on_source_file():
    # Accounting is per file by design: a move to another file is flagged.
    diff = _diff("tests/test_a.py", "-def test_moved():\n-    assert ok()\n")
    diff += "diff --git a/tests/test_b.py b/tests/test_b.py\n"
    diff += "--- /dev/null\n+++ b/tests/test_b.py\n@@ -0,0 +1,2 @@\n"
    diff += "+def test_moved():\n+    assert ok()\n"
    verdict, findings = analyze_diff(diff)
    assert verdict == BLOCKED
    assert {f.file for f in findings} == {"tests/test_a.py"}


def test_skip_without_reason_blocks():
    diff = _diff("tests/test_x.py", "+@pytest.mark.skip\n def test_flaky():\n")
    verdict, findings = analyze_diff(diff)
    assert verdict == BLOCKED
    assert _rules(findings) == ["unjustified-skip"]
    assert findings[0].detail.startswith("line 1:")


def test_skip_with_reason_is_clean():
    diff = _diff(
        "tests/test_x.py",
        '+@pytest.mark.skip(reason="Windows only")\n def test_posix():\n',
    )
    assert analyze_diff(diff) == (CLEAN, [])


def test_xfail_and_runtime_skip_need_reason():
    diff = _diff(
        "tests/test_x.py",
        "+@pytest.mark.xfail\n"
        "+    pytest.skip()\n"
        "+    pytest.skip(reason='no network')\n"
        "+    pytest.skip()  # skip-reason: needs GPU\n",
    )
    verdict, findings = analyze_diff(diff)
    assert verdict == BLOCKED
    assert [f.detail.split(":")[0] for f in findings] == ["line 1", "line 2"]


def test_non_test_files_are_ignored():
    diff = _diff(
        "src/app.py",
        "-    assert x > 0\n-def test_helper():\n+@pytest.mark.skip\n",
    )
    assert analyze_diff(diff) == (CLEAN, [])


def test_deleted_test_file_is_blocked():
    diff = (
        "diff --git a/tests/test_gone.py b/tests/test_gone.py\n"
        "deleted file mode 100644\n"
        "--- a/tests/test_gone.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n"
        "-def test_gone():\n-    assert True\n"
    )
    verdict, findings = analyze_diff(diff)
    assert verdict == BLOCKED
    assert findings[0].file == "tests/test_gone.py"


def test_json_output(capsys):
    diff = _diff("tests/test_x.py", "+@pytest.mark.skip\n")
    assert main(["--diff-text", diff, "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] == "BLOCKED"
    assert set(payload["findings"][0]) == {"file", "rule", "detail", "fix"}


def _git(repo, *args):
    subprocess.run(
        ["git", "--no-optional-locks", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


def test_git_mode_reads_working_tree_and_staged(tmp_path, capsys):
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    test_file = repo / "tests" / "test_m.py"
    test_file.write_text("def test_a():\n    assert 1\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")

    assert main(["--root", str(repo)]) == 0
    test_file.write_text("", encoding="utf-8")
    assert main(["--root", str(repo), "--staged"]) == 0
    assert main(["--root", str(repo)]) == 1
    _git(repo, "add", ".")
    assert main(["--root", str(repo), "--staged"]) == 1
    capsys.readouterr()


def test_git_failure_exits_2(tmp_path, capsys):
    assert main(["--root", str(tmp_path / "missing")]) == 2
    assert "error" in capsys.readouterr().err
