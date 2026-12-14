"""Tests for src/status.py -- one command that says how everything is."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from src import status
from src.status import Check, collect_checks, format_report, main


def _make_vault(root: Path) -> Path:
    (root / "00_System").mkdir(parents=True)
    (root / "20_Checkpoints").mkdir()
    return root


def _init_repo(root: Path) -> None:
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@t.t"],
        ["config", "user.name", "t"],
    ):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _write_note(vault: Path, relpath: str, content: str = "# note\n") -> Path:
    path = vault / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _write_graph(path: Path, node_relpaths: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    graph = {
        "schema_version": 1,
        "nodes": [
            {
                "id": rel,
                "stem": Path(rel).stem,
                "title": None,
                "type": None,
                "tags": [],
            }
            for rel in node_relpaths
        ],
        "edges": [],
        "summary": {
            "nodes": len(node_relpaths),
            "edges": 0,
            "edges_extracted": 0,
            "edges_inferred": 0,
        },
    }
    path.write_text(json.dumps(graph, sort_keys=True), encoding="utf-8")


# --- rendering ------------------------------------------------------------


def test_report_marks_a_failing_check_distinctly_from_a_passing_one():
    # Arrange
    checks = [
        Check(name="vault", ok=True, detail="/some/vault"),
        Check(name="graph", ok=False, detail="stale"),
    ]

    # Act
    report = format_report(checks)

    # Assert
    assert "vault" in report and "graph" in report
    assert report.index("vault") < report.index("graph")


def test_report_states_how_many_checks_failed():
    checks = [Check(name="a", ok=True, detail=""), Check(name="b", ok=False, detail="")]

    assert "1" in format_report(checks)


def test_report_of_an_all_green_run_says_so():
    report = format_report([Check(name="a", ok=True, detail="fine")])

    assert "0" in report or "ready" in report.lower()


def test_report_includes_coverage_line():
    checks = [
        Check(
            name="graph",
            ok=True,
            detail="fresh",
            coverage="graph checked against 2 note(s)",
        ),
    ]

    report = format_report(checks)

    assert "Coverage:" in report
    assert "2 note(s)" in report


def test_a_check_can_carry_a_remedy_and_the_report_shows_it():
    checks = [Check(name="vault", ok=False, detail="missing", remedy="set VAULT_ROOT")]

    assert "set VAULT_ROOT" in format_report(checks)


# --- what it actually inspects --------------------------------------------


def test_reports_the_vault_path_and_where_it_came_from(tmp_path, monkeypatch):
    vault = _make_vault(tmp_path / "v")
    monkeypatch.setenv("VAULT_ROOT", str(vault))

    checks = collect_checks(vault=None, root=tmp_path)

    vault_check = next(c for c in checks if c.name == "vault")
    assert vault_check.ok
    assert str(vault) in vault_check.detail
    assert "VAULT_ROOT" in vault_check.detail


def test_a_broken_vault_is_reported_rather_than_crashing(tmp_path, monkeypatch):
    """Status must survive the very problem it exists to diagnose."""
    monkeypatch.setenv("VAULT_ROOT", str(tmp_path / "ghost"))

    checks = collect_checks(vault=None, root=tmp_path)

    vault_check = next(c for c in checks if c.name == "vault")
    assert not vault_check.ok
    assert "does not exist" in vault_check.detail


def test_reports_a_missing_graph_as_not_ok(tmp_path, monkeypatch):
    vault = _make_vault(tmp_path / "v")
    monkeypatch.setenv("VAULT_ROOT", str(vault))

    checks = collect_checks(vault=None, root=tmp_path)

    graph = next(c for c in checks if c.name == "graph")
    assert not graph.ok
    assert graph.remedy and "vault_graph" in graph.remedy


def test_graph_check_reports_fresh_state_with_coverage(tmp_path, monkeypatch):
    """T09 (M05/TD13): the graph check uses the full freshness gate and reports
    the observed universe (notes measured), not just a bare mtime comparison."""
    vault = _make_vault(tmp_path / "v")
    _write_note(vault, "00_System/a.md")
    graph = vault / ".frankenbrain" / "graph.json"
    _write_graph(graph, ["00_System/a.md"])
    future = time.time() + 10
    os.utime(graph, (future, future))
    monkeypatch.setenv("VAULT_ROOT", str(vault))

    checks = collect_checks(vault=None, root=tmp_path)

    graph_check = next(c for c in checks if c.name == "graph")
    assert graph_check.ok
    assert "fresh" in graph_check.detail
    assert graph_check.coverage and "1 note" in graph_check.coverage


def test_graph_check_reports_missing_state(tmp_path, monkeypatch):
    vault = _make_vault(tmp_path / "v")
    _write_note(vault, "00_System/a.md")
    monkeypatch.setenv("VAULT_ROOT", str(vault))

    checks = collect_checks(vault=None, root=tmp_path)

    graph_check = next(c for c in checks if c.name == "graph")
    assert not graph_check.ok
    assert "missing" in graph_check.detail
    assert graph_check.remedy and "vault_graph" in graph_check.remedy


def test_graph_check_reports_corrupt_state(tmp_path, monkeypatch):
    vault = _make_vault(tmp_path / "v")
    _write_note(vault, "00_System/a.md")
    graph = vault / ".frankenbrain" / "graph.json"
    graph.parent.mkdir(parents=True, exist_ok=True)
    graph.write_text("{ not json", encoding="utf-8")
    monkeypatch.setenv("VAULT_ROOT", str(vault))

    checks = collect_checks(vault=None, root=tmp_path)

    graph_check = next(c for c in checks if c.name == "graph")
    assert not graph_check.ok
    assert "corrupt" in graph_check.detail


def test_graph_check_reports_stale_state(tmp_path, monkeypatch):
    vault = _make_vault(tmp_path / "v")
    _write_note(vault, "00_System/a.md")
    graph = vault / ".frankenbrain" / "graph.json"
    _write_graph(graph, ["00_System/a.md"])
    past = time.time() - 100
    os.utime(graph, (past, past))
    _write_note(vault, "00_System/b.md")  # newer than the backdated graph
    monkeypatch.setenv("VAULT_ROOT", str(vault))

    checks = collect_checks(vault=None, root=tmp_path)

    graph_check = next(c for c in checks if c.name == "graph")
    assert not graph_check.ok
    assert "stale" in graph_check.detail
    assert graph_check.remedy and "vault_graph" in graph_check.remedy


def test_reports_a_stale_descriptor_when_it_is_the_source(tmp_path, monkeypatch):
    """The descriptor declares a vault that is not the one in use and nothing
    overrides it: status surfaces the drift instead of letting it rot."""
    vault = _make_vault(tmp_path / "v")
    monkeypatch.delenv("VAULT_ROOT", raising=False)
    monkeypatch.setattr("src.workspace.LEGACY_DEFAULT_VAULT", vault)
    descriptor = tmp_path / ".frankenbrain" / "frankenbrain-workspace.yaml"
    descriptor.parent.mkdir(parents=True)
    descriptor.write_text(
        "repos:\n  vault:\n    local_path: ../frankenbrain-vault\n", encoding="utf-8"
    )

    checks = collect_checks(vault=None, root=tmp_path)

    descriptor_check = next(c for c in checks if c.name == "workspace-descriptor")
    assert not descriptor_check.ok


def test_descriptor_is_overridden_by_va_root(tmp_path, monkeypatch):
    """VAULT_ROOT is the documented remedy for drift; an explicit override is
    not a problem."""
    vault = _make_vault(tmp_path / "v")
    monkeypatch.setenv("VAULT_ROOT", str(vault))
    descriptor = tmp_path / ".frankenbrain" / "frankenbrain-workspace.yaml"
    descriptor.parent.mkdir(parents=True)
    descriptor.write_text(
        "repos:\n  vault:\n    local_path: ../frankenbrain-vault\n", encoding="utf-8"
    )

    checks = collect_checks(vault=None, root=tmp_path)

    descriptor_check = next(c for c in checks if c.name == "workspace-descriptor")
    assert descriptor_check.ok


def test_reports_vault_git_state(tmp_path, monkeypatch):
    vault = _make_vault(tmp_path / "v")
    _init_repo(vault)
    monkeypatch.setenv("VAULT_ROOT", str(vault))

    checks = collect_checks(vault=None, root=tmp_path)

    assert any(c.name == "vault-git" for c in checks)


def test_vault_git_timeout_is_not_reported_as_missing_git(tmp_path, monkeypatch):
    # D036: a slow mount used to surface as "git unavailable -> install git".
    def slow_run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(status.subprocess, "run", slow_run)

    check = status._check_vault_git(tmp_path)

    assert not check.ok
    assert "timed out" in check.detail
    assert check.remedy != "install git"


def test_vault_git_missing_binary_still_says_install_git(tmp_path, monkeypatch):
    def no_git(args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(status.subprocess, "run", no_git)

    check = status._check_vault_git(tmp_path)

    assert (check.ok, check.detail, check.remedy) == (
        False,
        "git unavailable",
        "install git",
    )


def test_vault_git_check_is_read_only_with_mount_budget(tmp_path, monkeypatch):
    seen = {}

    def fake_run(args, **kwargs):
        seen["args"], seen["timeout"] = args, kwargs["timeout"]
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(status.subprocess, "run", fake_run)

    check = status._check_vault_git(tmp_path)

    assert check.ok
    assert "--no-optional-locks" in seen["args"]
    assert seen["timeout"] >= 15


# --- CLI ------------------------------------------------------------------


def test_main_exits_nonzero_when_something_is_broken(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("VAULT_ROOT", str(tmp_path / "ghost"))

    code = main(["--root", str(tmp_path)])

    assert code != 0
    assert "vault" in capsys.readouterr().out


def test_main_names_every_check_it_ran(tmp_path, monkeypatch, capsys):
    vault = _make_vault(tmp_path / "v")
    monkeypatch.setenv("VAULT_ROOT", str(vault))

    main(["--root", str(tmp_path)])

    out = capsys.readouterr().out
    assert "vault" in out and "graph" in out


def test_default_root_is_the_core_not_the_working_directory(tmp_path, monkeypatch):
    """`fbk status` runs from any directory; it must still read the core's descriptor."""
    vault = _make_vault(tmp_path / "v")
    monkeypatch.setenv("VAULT_ROOT", str(vault))
    monkeypatch.chdir(tmp_path)

    checks = collect_checks(vault=None)

    descriptor = next(c for c in checks if c.name == "workspace-descriptor")
    assert descriptor.detail == "overridden by VAULT_ROOT"
