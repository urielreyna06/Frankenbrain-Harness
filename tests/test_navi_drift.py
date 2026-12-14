"""RED tests for src/navi_drift.py (N3 -- read-only drift diagnostics).

Contract locked here (decision-log 2026-08-11, N3 row of spec-knowledge-graph):

- Emitted diagnostics: ``broken_edge`` (m == 0, ERROR), ``ambiguous_edge``
  (m >= 2, WARNING, sorted candidates), ``target_resolves_outside_node_set``
  (m == 1 and the only match lives in a dot-directory, INFO), ``stale_pointer``
  (ERROR), ``count_drift`` (ERROR), ``orphan`` (INFO).
- ``unresolved_target`` is a *derived* property (broken OR ambiguous), never an
  emitted diagnostic.
- m is measured against the full current ``load_notes`` universe, dot-directory
  notes included. The four categories are mutually exclusive and exhaustive:
  ``resolved + outside_node_set + broken + ambiguous == len(edges)``.
- ``count_drift`` re-measures with N1's filters (``vault_graph.build_graph``);
  broken/ambiguous edges still count as extracted edges. Each difference is
  ``{counter: {"graph": X, "measured": Y}}`` for the five counters
  (schema_version, nodes, edges, edges_extracted, edges_inferred).
- ``orphan`` covers every graph.json node with no folder-taxonomy filter: no
  outgoing edge (any ``from``) and no incoming edge (non-null ``to``). An edge
  with ``to: null`` still gives its ``from`` node an outgoing edge.
- ``stale_pointer`` composes ``vault_links.stale_pointer``; ``(None, [])`` is
  absence, not staleness.
- CLI exit codes: 0 = no ERROR/WARNING; 1 = at least one ERROR/WARNING;
  2 = vault/environment error (missing vault, invalid ``--out``, write error);
  3 = graph.json missing; 4 = graph.json invalid; 5 = schema invalid.
- ``--out`` writes the same bytes as stdout, overwriting unconditionally,
  without creating parent directories. ``.frankenbrain/report.json`` is allowed;
  the canonical taxonomy folders (``00_System|10_Specs|20_Checkpoints|30_Skills``)
  and the protected names ``graph.json`` / ``session-pack.md`` /
  ``decision-log.md`` are rejected anywhere (exit 2).

These tests are RED by design: ``src/navi_drift.py`` does not exist yet, so
pytest fails at collection with ImportError. No stub is provided.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from src import navi_drift
from src.navi_drift import count_drift, main, report
from src.navi_query import load_graph
from src._vault import load_notes
from src.vault_graph import build_graph

# --- Fixtures -----------------------------------------------------------------


def _write(vault: Path, rel: str, content: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _setup(tmp_path: Path, graph_notes: dict[str, str], current_notes=None):
    """Vault in the *current* state, graph.json from the *graph_notes* state.

    Simulates drift: the graph artifact lags the vault (or matches it when
    current_notes is None).
    """
    vault = tmp_path / "vault"
    for rel, content in graph_notes.items():
        _write(vault, rel, content)
    graph = build_graph(load_notes(vault))
    graph_path = vault / ".frankenbrain" / "graph.json"
    graph_path.parent.mkdir(parents=True, exist_ok=True)
    graph_path.write_text(
        json.dumps(graph, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    if current_notes is not None:
        for rel, content in current_notes.items():
            _write(vault, rel, content)
    return vault, graph_path


def _rebuild_graph(vault: Path, graph_path: Path) -> None:
    """Rewrite *graph_path* from the vault's current notes.

    Used by tests that add extra notes (checkpoints, session-pack) after
    ``_setup`` -- without this, ``src/graph_freshness.py``'s node-count check
    (unrelated to the check under test here) would reject the graph as stale
    before ``stale_pointer`` ever gets a chance to run.
    """
    graph = build_graph(load_notes(vault))
    graph_path.write_text(
        json.dumps(graph, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _pointer_notes(pointer: str, checkpoints: list[str]) -> dict[str, str]:
    notes = {
        "00_System/a.md": "[[b]]\n",
        "00_System/b.md": "Body.\n",
        "00_System/session-pack.md": f"# Pack\n\n- Latest checkpoint: [[{pointer}]].\n",
    }
    for name in checkpoints:
        notes[f"20_Checkpoints/{name}.md"] = "x"
    return notes


def _order_checkpoints(vault: Path, names: list[str]) -> None:
    """Give checkpoints strictly increasing mtimes in list order.

    Files written back-to-back can share an mtime tick (seen on NTFS), which
    turns a stale/current pointer into the unverifiable INFO case.
    """
    base = time.time() - 60 * len(names)
    for offset, name in enumerate(names):
        stamp = base + 60 * offset
        os.utime(vault / "20_Checkpoints" / f"{name}.md", (stamp, stamp))


def _find(result: dict, diagnostic: str) -> list[dict]:
    return [f for f in result["findings"] if f["diagnostic"] == diagnostic]


CLEAN = {
    "00_System/a.md": "See [[b]]\n",
    "00_System/b.md": "See [[c]]\n",
    "00_System/c.md": "Body.\n",
}

BROKEN = {
    "00_System/a.md": "See [[ghost]]\n",
    "00_System/b.md": "Body.\n",
}

AMBIGUOUS = {
    "x/dup.md": "# D1\n",
    "y/dup.md": "# D2\n",
    "00_System/link.md": "See [[dup]]\n",
}

DOT_TARGET = {
    ".claude/hidden.md": "# H\n",
    "00_System/ref.md": "See [[hidden]]\n",
}

FOUR_WAY = {
    "00_System/a.md": "[[b]]\n",
    "00_System/b.md": "Body.\n",
    "00_System/c.md": "[[hidden]]\n",
    "00_System/d.md": "[[missing]]\n",
    "00_System/e.md": "[[dup]]\n",
    "x/dup.md": "D1\n",
    "y/dup.md": "D2\n",
    ".claude/hidden.md": "H\n",
}


# --- Clean --------------------------------------------------------------------


def test_clean_no_findings(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    assert report(vault, load_graph(graph_path))["findings"] == []


def test_clean_exit_zero(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    assert main(["--vault", str(vault), "--graph", str(graph_path)]) == 0


def test_clean_deterministic_bytes(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    graph = load_graph(graph_path)
    first = json.dumps(report(vault, graph), sort_keys=True)
    second = json.dumps(report(vault, graph), sort_keys=True)
    assert first == second
    assert "timestamp" not in first


def test_clean_partition_resolved_equals_edges(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    graph = load_graph(graph_path)
    summary = report(vault, graph)["summary"]
    assert summary["edges_classified"] == len(graph["edges"]) == 2
    assert summary["resolved"] == 2
    assert summary["outside_node_set"] == 0
    assert summary["broken"] == 0
    assert summary["ambiguous"] == 0


# --- Classification / partition -----------------------------------------------


def test_broken_edge_classified(tmp_path):
    vault, graph_path = _setup(tmp_path, BROKEN)
    findings = _find(report(vault, load_graph(graph_path)), "broken_edge")
    assert len(findings) == 1
    assert findings[0]["classification"] == "broken"
    assert findings[0]["m"] == 0


def test_broken_edge_finding_fields(tmp_path):
    vault, graph_path = _setup(tmp_path, BROKEN)
    finding = _find(report(vault, load_graph(graph_path)), "broken_edge")[0]
    assert finding["severity"] == "ERROR"
    assert finding["source"] == "graph.json"
    assert finding["from"] == "00_System/a.md"
    assert finding["target"] == "ghost"
    assert finding["kind"] == "wikilink"
    assert finding["edge_key"]
    assert finding["candidates"] == []


def test_ambiguous_edge_classified_with_candidates(tmp_path):
    vault, graph_path = _setup(tmp_path, AMBIGUOUS)
    findings = _find(report(vault, load_graph(graph_path)), "ambiguous_edge")
    assert len(findings) == 1
    assert findings[0]["classification"] == "ambiguous"
    assert findings[0]["m"] == 2
    assert findings[0]["candidates"] == ["x/dup.md", "y/dup.md"]


def test_ambiguous_edge_severity_warning(tmp_path):
    vault, graph_path = _setup(tmp_path, AMBIGUOUS)
    finding = _find(report(vault, load_graph(graph_path)), "ambiguous_edge")[0]
    assert finding["severity"] == "WARNING"


def test_outside_node_set_info_finding(tmp_path):
    vault, graph_path = _setup(tmp_path, DOT_TARGET)
    findings = _find(
        report(vault, load_graph(graph_path)), "target_resolves_outside_node_set"
    )
    assert len(findings) == 1
    assert findings[0]["severity"] == "INFO"
    assert findings[0]["classification"] == "outside_node_set"
    assert findings[0]["m"] == 1


def test_partition_sums_to_edges(tmp_path):
    vault, graph_path = _setup(tmp_path, FOUR_WAY)
    graph = load_graph(graph_path)
    summary = report(vault, graph)["summary"]
    categories = ("resolved", "outside_node_set", "broken", "ambiguous")
    assert sum(summary[c] for c in categories) == len(graph["edges"])
    assert summary["resolved"] == 1
    assert summary["outside_node_set"] == 1
    assert summary["broken"] == 1
    assert summary["ambiguous"] == 1


def test_unresolved_target_is_derived_never_emitted(tmp_path):
    vault, graph_path = _setup(tmp_path, FOUR_WAY)
    result = report(vault, load_graph(graph_path))
    assert all(f["diagnostic"] != "unresolved_target" for f in result["findings"])


def test_resolved_node_missing_from_graph_node_set(tmp_path):
    """Approved case: an m == 1 non-dot target outside graph.json's node set is
    classified resolved (no edge finding); count_drift reports the missing node."""
    vault, graph_path = _setup(
        tmp_path,
        {"00_System/a.md": "[[b]]\n"},
        {"00_System/a.md": "[[b]]\n", "00_System/b.md": "Body.\n"},
    )
    graph = load_graph(graph_path)
    result = report(vault, graph)
    edge_diagnostics = {
        "broken_edge",
        "ambiguous_edge",
        "target_resolves_outside_node_set",
    }
    assert not [f for f in result["findings"] if f["diagnostic"] in edge_diagnostics]
    cd = _find(result, "count_drift")
    assert cd
    assert cd[0]["differences"]["nodes"] == {"graph": 1, "measured": 2}


# --- stale_pointer ------------------------------------------------------------


def _git(
    vault: Path, *args: str, env: dict | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(vault), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def _init_git(vault: Path) -> None:
    subprocess.run(["git", "init", "-q", str(vault)], check=True, capture_output=True)
    _git(vault, "config", "user.email", "t@t")
    _git(vault, "config", "user.name", "t")


def _commit_at(vault: Path, message: str, iso_ts: str) -> None:
    env = {**os.environ, "GIT_AUTHOR_DATE": iso_ts, "GIT_COMMITTER_DATE": iso_ts}
    _git(vault, "add", "-A", env=env)
    _git(vault, "commit", "-qm", message, env=env)


def test_stale_pointer_finding_fields(tmp_path):
    """``_setup`` writes plain files with no ``git init`` -- so under the
    confidence-graded semantics (Ronda 13, decision-log 2026-08-15) this
    resolves via mtime only, never git. Severity is WARNING, not the ERROR
    this test asserted before the fix: only git-confirmed ordering may
    raise ERROR now. ``pointed``/``newer`` are unchanged; ``ordering_source``/
    ``confidence``/``reason`` are new, additive fields."""
    vault, graph_path = _setup(
        tmp_path,
        _pointer_notes("2026-08-05-first", ["2026-08-05-first", "2026-08-06-second"]),
    )
    _order_checkpoints(vault, ["2026-08-05-first", "2026-08-06-second"])
    findings = _find(report(vault, load_graph(graph_path)), "stale_pointer")
    assert len(findings) == 1
    assert findings[0]["severity"] == "WARNING"
    assert findings[0]["source"] == "vault"
    assert findings[0]["pointed"] == "2026-08-05-first"
    assert findings[0]["newer"] == ["2026-08-06-second"]
    assert findings[0]["ordering_source"] == "mtime"
    assert findings[0]["confidence"] == "low"
    assert findings[0]["reason"]


def test_stale_pointer_git_confirmed_is_error(tmp_path):
    """The real B14 shape, proven by git history -- must still be ERROR."""
    vault, graph_path = _setup(tmp_path, CLEAN)
    _init_git(vault)
    _write(vault, "20_Checkpoints/2026-08-05-first.md", "x")
    _write(
        vault,
        "00_System/session-pack.md",
        "# Pack\n\n- Latest checkpoint: [[2026-08-05-first]].\n",
    )
    _commit_at(vault, "old checkpoint + pointer", "2026-08-05T10:00:00-05:00")
    _write(vault, "20_Checkpoints/2026-08-06-second.md", "x")
    _commit_at(vault, "new checkpoint", "2026-08-06T10:00:00-05:00")

    findings = _find(report(vault, load_graph(graph_path)), "stale_pointer")

    assert len(findings) == 1
    assert findings[0]["severity"] == "ERROR"
    assert findings[0]["ordering_source"] == "git"
    assert findings[0]["confidence"] == "high"
    assert findings[0]["pointed"] == "2026-08-05-first"
    assert findings[0]["newer"] == ["2026-08-06-second"]


def test_stale_pointer_git_confirmed_fails_cli_exit_code(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    _init_git(vault)
    _write(vault, "20_Checkpoints/2026-08-05-first.md", "x")
    _write(
        vault,
        "00_System/session-pack.md",
        "# Pack\n\n- Latest checkpoint: [[2026-08-05-first]].\n",
    )
    _commit_at(vault, "old checkpoint + pointer", "2026-08-05T10:00:00-05:00")
    _write(vault, "20_Checkpoints/2026-08-06-second.md", "x")
    _commit_at(vault, "new checkpoint", "2026-08-06T10:00:00-05:00")
    _rebuild_graph(vault, graph_path)  # keep the freshness gate out of this

    assert main(["--vault", str(vault), "--graph", str(graph_path)]) == 1


def test_stale_pointer_unverifiable_is_info_not_error(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    _write(vault, "20_Checkpoints/ckpt-tied-1.md", "x")
    _write(vault, "20_Checkpoints/ckpt-tied-2.md", "x")
    _write(
        vault,
        "00_System/session-pack.md",
        "# Pack\n\n- Latest checkpoint: [[ckpt-tied-1]].\n",
    )
    tied = time.time()
    os.utime(vault / "20_Checkpoints" / "ckpt-tied-1.md", (tied, tied))
    os.utime(vault / "20_Checkpoints" / "ckpt-tied-2.md", (tied, tied))

    findings = _find(report(vault, load_graph(graph_path)), "stale_pointer")

    assert len(findings) == 1
    assert findings[0]["severity"] == "INFO"
    assert findings[0]["ordering_source"] == "unverifiable"
    assert findings[0]["confidence"] == "none"
    assert findings[0]["newer"] == []


def test_stale_pointer_unverifiable_does_not_fail_cli_exit_code(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    _write(vault, "20_Checkpoints/ckpt-tied-1.md", "x")
    _write(vault, "20_Checkpoints/ckpt-tied-2.md", "x")
    _write(
        vault,
        "00_System/session-pack.md",
        "# Pack\n\n- Latest checkpoint: [[ckpt-tied-1]].\n",
    )
    tied = time.time()
    os.utime(vault / "20_Checkpoints" / "ckpt-tied-1.md", (tied, tied))
    os.utime(vault / "20_Checkpoints" / "ckpt-tied-2.md", (tied, tied))
    _rebuild_graph(vault, graph_path)  # keep the freshness gate out of this
    future = tied + 10
    os.utime(graph_path, (future, future))

    assert main(["--vault", str(vault), "--graph", str(graph_path)]) == 0


def test_current_pointer_silent(tmp_path):
    vault, graph_path = _setup(
        tmp_path,
        _pointer_notes("2026-08-06-second", ["2026-08-05-first", "2026-08-06-second"]),
    )
    _order_checkpoints(vault, ["2026-08-05-first", "2026-08-06-second"])
    assert not _find(report(vault, load_graph(graph_path)), "stale_pointer")


def test_missing_pack_absence_not_staleness(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    assert not _find(report(vault, load_graph(graph_path)), "stale_pointer")


# --- orphans ------------------------------------------------------------------


def test_isolated_node_is_orphan(tmp_path):
    notes = {
        "00_System/a.md": "[[b]]\n",
        "00_System/b.md": "Body.\n",
        "00_System/isolated.md": "No links.\n",
    }
    vault, graph_path = _setup(tmp_path, notes)
    findings = _find(report(vault, load_graph(graph_path)), "orphan")
    assert [f["node"] for f in findings] == ["00_System/isolated.md"]
    assert findings[0]["severity"] == "INFO"


def test_outgoing_null_edge_not_orphan(tmp_path):
    vault, graph_path = _setup(tmp_path, {"00_System/a.md": "[[ghost]]\n"})
    assert not _find(report(vault, load_graph(graph_path)), "orphan")


def test_incoming_target_not_orphan(tmp_path):
    vault, graph_path = _setup(
        tmp_path, {"00_System/a.md": "[[b]]\n", "00_System/b.md": "Body.\n"}
    )
    assert not _find(report(vault, load_graph(graph_path)), "orphan")


# --- count_drift --------------------------------------------------------------


def test_no_count_drift_when_counts_match(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    assert not _find(report(vault, load_graph(graph_path)), "count_drift")


def test_node_count_drift_differences(tmp_path):
    vault, graph_path = _setup(
        tmp_path,
        {"00_System/a.md": "[[b]]\n"},
        {"00_System/a.md": "[[b]]\n", "00_System/b.md": "Body.\n"},
    )
    graph = load_graph(graph_path)
    cd = _find(report(vault, graph), "count_drift")
    assert cd
    assert cd[0]["differences"]["nodes"] == {"graph": 1, "measured": 2}


def test_differences_shape_graph_measured(tmp_path):
    vault, graph_path = _setup(
        tmp_path,
        {"00_System/a.md": "[[b]]\n"},
        {"00_System/a.md": "[[b]]\n", "00_System/b.md": "Body.\n"},
    )
    differences = count_drift(load_graph(graph_path), load_notes(vault))
    assert differences["nodes"] == {"graph": 1, "measured": 2}
    for value in differences.values():
        assert set(value) == {"graph", "measured"}


def test_broken_edges_still_count_as_extracted(tmp_path):
    vault, graph_path = _setup(tmp_path, BROKEN)
    differences = count_drift(load_graph(graph_path), load_notes(vault))
    assert "edges" not in differences
    assert "edges_extracted" not in differences


def test_schema_version_drift_via_monkeypatch(tmp_path, monkeypatch):
    vault, graph_path = _setup(tmp_path, CLEAN)

    def fake_build_graph(notes):
        return {
            "schema_version": 99,
            "nodes": [],
            "edges": [],
            "summary": {
                "nodes": 0,
                "edges": 0,
                "edges_extracted": 0,
                "edges_inferred": 0,
            },
        }

    monkeypatch.setattr(navi_drift, "build_graph", fake_build_graph)
    differences = count_drift(load_graph(graph_path), load_notes(vault))
    assert differences["schema_version"] == {"graph": 1, "measured": 99}


def test_all_five_counters_compared(tmp_path, monkeypatch):
    vault, graph_path = _setup(tmp_path, CLEAN)

    def fake_build_graph(notes):
        return {
            "schema_version": 9,
            "nodes": [],
            "edges": [],
            "summary": {
                "nodes": 0,
                "edges": 0,
                "edges_extracted": 0,
                "edges_inferred": 1,
            },
        }

    monkeypatch.setattr(navi_drift, "build_graph", fake_build_graph)
    differences = count_drift(load_graph(graph_path), load_notes(vault))
    assert set(differences) == {
        "schema_version",
        "nodes",
        "edges",
        "edges_extracted",
        "edges_inferred",
    }


# --- Freshness gate ------------------------------------------------------------


def test_freshness_gate_rejects_stale_graph(tmp_path, capsys):
    vault, graph_path = _setup(tmp_path, CLEAN)
    past = time.time() - 100
    os.utime(graph_path, (past, past))
    _write(vault, "00_System/a.md", "See [[b]] and more.\n")

    code = main(["--vault", str(vault), "--graph", str(graph_path)])
    captured = capsys.readouterr()

    assert code == navi_drift.GRAPH_STALE_EXIT_CODE == 10
    assert captured.out == ""
    assert captured.err.strip()


def test_freshness_gate_allows_fresh_graph(tmp_path, capsys):
    vault, graph_path = _setup(tmp_path, CLEAN)

    code = main(["--vault", str(vault), "--graph", str(graph_path)])
    captured = capsys.readouterr()

    assert code == 0
    assert json.loads(captured.out)["findings"] == []


# --- Exit codes ---------------------------------------------------------------


def test_exit_1_on_error(tmp_path):
    vault, graph_path = _setup(tmp_path, BROKEN)
    assert main(["--vault", str(vault), "--graph", str(graph_path)]) == 1


def test_exit_0_with_only_info_findings(tmp_path):
    vault, graph_path = _setup(tmp_path, DOT_TARGET)
    assert main(["--vault", str(vault), "--graph", str(graph_path)]) == 0


def test_exit_2_vault_missing(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    missing = tmp_path / "does-not-exist"
    assert main(["--vault", str(missing), "--graph", str(graph_path)]) == 2


def test_exit_3_graph_missing(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    code = main(["--vault", str(vault), "--graph", str(tmp_path / "graph.json")])
    assert code == 3


def test_exit_4_graph_invalid(tmp_path):
    graph_path = tmp_path / "graph.json"
    graph_path.write_text("{ not json", encoding="utf-8")
    code = main(["--vault", str(tmp_path), "--graph", str(graph_path)])
    assert code == 4


def test_exit_5_schema_invalid(tmp_path):
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(
        '{"schema_version": 99, "nodes": [], "edges": []}', encoding="utf-8"
    )
    code = main(["--vault", str(tmp_path), "--graph", str(graph_path)])
    assert code == 5


# --- --out --------------------------------------------------------------------


def test_out_same_bytes_as_stdout(tmp_path, capsys):
    vault, graph_path = _setup(tmp_path, CLEAN)
    out = tmp_path / "report.json"
    code = main(["--vault", str(vault), "--graph", str(graph_path), "--out", str(out)])
    assert code == 0
    assert out.read_text(encoding="utf-8") == capsys.readouterr().out


def test_out_overwrites_existing(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    out = tmp_path / "report.json"
    out.write_text("old content", encoding="utf-8")
    code = main(["--vault", str(vault), "--graph", str(graph_path), "--out", str(out)])
    assert code == 0
    text = out.read_text(encoding="utf-8")
    assert "old content" not in text
    assert json.loads(text)["findings"] == []


def test_out_no_parent_creation(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    out = tmp_path / "no-such-dir" / "report.json"
    code = main(["--vault", str(vault), "--graph", str(graph_path), "--out", str(out)])
    assert code == 2
    assert not (tmp_path / "no-such-dir").exists()


def test_out_frankenbrain_allowed(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    out = vault / ".frankenbrain" / "report.json"
    code = main(["--vault", str(vault), "--graph", str(graph_path), "--out", str(out)])
    assert code == 0
    assert out.is_file()


def test_out_rejects_canonical_folder(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    out = vault / "00_System" / "report.json"
    code = main(["--vault", str(vault), "--graph", str(graph_path), "--out", str(out)])
    assert code == 2
    assert not out.exists()


def test_out_rejects_protected_names(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    for name in ("graph.json", "session-pack.md", "decision-log.md"):
        out = tmp_path / "custom" / name
        code = main(
            ["--vault", str(vault), "--graph", str(graph_path), "--out", str(out)]
        )
        assert code == 2
        assert not out.exists()


def test_out_write_error_exit_2(tmp_path):
    vault, graph_path = _setup(tmp_path, CLEAN)
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    out = blocker / "report.json"
    code = main(["--vault", str(vault), "--graph", str(graph_path), "--out", str(out)])
    assert code == 2


def test_out_writes_report_with_findings(tmp_path):
    vault, graph_path = _setup(tmp_path, BROKEN)
    out = tmp_path / "report.json"
    code = main(["--vault", str(vault), "--graph", str(graph_path), "--out", str(out)])
    assert code == 1
    data = json.loads(out.read_text(encoding="utf-8"))
    assert any(f["diagnostic"] == "broken_edge" for f in data["findings"])


# --- I/O reduction (T08 / TD03) ------------------------------------------------


def test_report_builds_graph_once_with_drift(tmp_path, monkeypatch):
    """T08 (TD03): ``report`` must re-measure the graph exactly once even when
    there is count_drift. Before the fix it called ``build_graph`` twice --
    once inside ``count_drift`` and again to fill the count_drift finding's
    ``measured`` field."""
    vault, graph_path = _setup(
        tmp_path,
        {"00_System/a.md": "[[b]]\n"},
        {"00_System/a.md": "[[b]]\n", "00_System/b.md": "Body.\n"},
    )
    graph = load_graph(graph_path)
    calls: list[dict] = []
    real_build_graph = navi_drift.build_graph

    def counting_build_graph(notes):
        calls.append(notes)
        return real_build_graph(notes)

    monkeypatch.setattr(navi_drift, "build_graph", counting_build_graph)
    report(vault, graph)
    assert len(calls) == 1


def test_report_classifies_each_edge_once(tmp_path, monkeypatch):
    """T08 (TD03): each edge must be classified exactly once. Before the fix
    ``report`` classified every edge twice -- once in ``diagnose_edges`` and
    again for the summary counters."""
    vault, graph_path = _setup(tmp_path, CLEAN)
    graph = load_graph(graph_path)
    calls: list[dict] = []
    real_classify = navi_drift._classify_edge_with_index

    def counting_classify(edge, index):
        calls.append(edge)
        return real_classify(edge, index)

    monkeypatch.setattr(navi_drift, "_classify_edge_with_index", counting_classify)
    report(vault, graph)
    assert len(calls) == len(graph["edges"])


def test_stem_index_maps_stems_to_paths(tmp_path):
    """T08 (TD03): the stem index maps each stem to every note path with that
    stem, so classification is a lookup instead of a full scan per edge."""
    notes = {
        "00_System/a.md": "x",
        "x/dup.md": "y",
        "y/dup.md": "z",
        "00_System/b.md": "w",
    }
    index = navi_drift._stem_index(notes)
    assert index["a"] == ["00_System/a.md"]
    assert index["b"] == ["00_System/b.md"]
    assert index["dup"] == ["x/dup.md", "y/dup.md"]
    assert sorted(index) == ["a", "b", "dup"]


def test_classify_edge_with_index_matches_classify_edge(tmp_path):
    """T08 (TD03): the index-backed classifier agrees with the scanning one on
    every classification category."""
    notes = {
        "00_System/a.md": "[[b]]\n",
        "00_System/b.md": "Body.\n",
        "x/dup.md": "D1\n",
        "y/dup.md": "D2\n",
        ".claude/hidden.md": "H\n",
    }
    index = navi_drift._stem_index(notes)
    for edge in (
        {"from": "00_System/a.md", "target": "b", "kind": "wikilink"},
        {"from": "00_System/a.md", "target": "ghost", "kind": "wikilink"},
        {"from": "00_System/a.md", "target": "dup", "kind": "wikilink"},
        {"from": "00_System/a.md", "target": "hidden", "kind": "wikilink"},
    ):
        assert navi_drift._classify_edge_with_index(
            edge, index
        ) == navi_drift.classify_edge(edge, notes)
