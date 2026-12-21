from src import ci_selfheal


def paths_of(log: str) -> list[str]:
    paths, _protected, _warnings = ci_selfheal.triage_paths(log)
    return paths


def test_table_fail_row_with_indented_pytest_line():
    log = "pytest   FAIL\n  tests/test_x.py:42: AssertionError"
    assert paths_of(log) == ["tests/test_x.py"]


def test_indented_lint_line_with_column():
    assert paths_of("  src/a.py:5:3: E123 bad") == ["src/a.py"]


def test_protected_path_in_tabular_output_is_flagged():
    paths, protected, _ = ci_selfheal.triage_paths("  hooks/ci_check.py:11: error")
    assert paths == ["hooks/ci_check.py"]
    assert protected == ["hooks/ci_check.py"]


def test_table_prefix_on_same_line():
    assert paths_of("pytest   FAIL   tests/test_y.py:7: boom") == ["tests/test_y.py"]


def test_windows_separators():
    assert paths_of("  tests\\test_w.py:3: Error") == ["tests/test_w.py"]


def test_urls_are_not_paths():
    log = "  https://example.com/a.py:3: x\nsee http://host/b.py:9"
    assert paths_of(log) == []


def test_mid_line_text_is_not_captured():
    assert paths_of("error while reading src/mid.py:5: oops") == []


def test_parent_traversal_and_foreign_absolute_are_skipped():
    log = "  ../outside.py:1: e\n  /etc/evil.py:2: e\n  C:\\elsewhere\\x.py:3: e"
    assert paths_of(log) == []


def test_existing_formats_still_work():
    log = "FAILED tests/test_a.py::test_one - boom\nwould reformat src/b.py"
    assert paths_of(log) == ["src/b.py", "tests/test_a.py"]


def test_tabular_pattern_does_not_match_drive_or_share_paths():
    for path in (r"C:\elsewhere\x.py", r"\\server\share\x.py", "/tmp/x.py"):
        assert not ci_selfheal.PATH_PATTERN.search(f"  {path}:7: error")
