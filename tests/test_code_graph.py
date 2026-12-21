"""Tests for src/code_graph.py (N4 -- deterministic static code graph).

Contract locked here:

- Nodes are repo-relative POSIX paths of ``.py`` files under ``src/`` and
  ``tests/``; identity is the relpath. ``kind`` is ``module`` for ``src/``
  files and ``test`` for ``tests/`` files.
- ``import`` edges connect a module to a module it imports (resolved to a
  repo file). When the importing file lives under ``tests/`` and the target
  under ``src/``, the edge kind is ``test-covers`` instead of ``import``.
- Every edge carries ``provenance: "EXTRACTED"``. There is no inferred pass
  in N4, so ``edges_inferred`` is always 0 by construction.
- Imports that do not resolve to a repo module (stdlib, third-party, bare
  fallback names) are dropped: no node, no edge.
- ``code_graph.json`` is byte-deterministic: sorted nodes/edges, sorted keys,
  no timestamps, ``ensure_ascii=False``. Indexing twice yields identical bytes.

Spec: vault ``10_Specs/spec-knowledge-graph.md`` (SS4.1, N4 row).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.code_graph import (
    build_code_graph,
    index_code,
    load_python_files,
    main,
    query_callees,
    query_callers,
)

# --- Fixtures copied literally from real repo files (spec SS6 requirement) ---

#: Literal import block from src/vault_graph.py (lines 25-45).
VAULT_GRAPH_IMPORTS = """from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

try:
    from src._vault import load_notes
    from src.vault_links import extract_links, strip_code
    from src.vault_resolve import resolve_vault_arg
    from src.vault_search import _frontmatter, parse_tags
    from src.telemetry import emit_event
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import load_notes  # type: ignore[no-redef]
    from vault_links import extract_links, strip_code  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]
    from vault_search import _frontmatter, parse_tags  # type: ignore[no-redef]
    from telemetry import emit_event  # type: ignore[no-redef]
"""

#: Literal import block from src/navi_query.py (lines 25-45).
NAVI_QUERY_IMPORTS = """from __future__ import annotations

import argparse
import json
import sys
import time
from collections import deque
from pathlib import Path

try:
    from src._vault import DEFAULT_VAULT
    from src.telemetry import content_sha256, emit_event
    from src.vault_graph import SCHEMA_VERSION
    from src.workspace import resolve_default_telemetry_path
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import DEFAULT_VAULT  # type: ignore[no-redef]
    from telemetry import content_sha256, emit_event  # type: ignore[no-redef]
    from vault_graph import SCHEMA_VERSION  # type: ignore[no-redef]
"""

#: Literal import block from tests/test_vault_graph.py (lines 18-32).
TEST_VAULT_GRAPH_IMPORTS = """from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.vault_graph import (
    build_graph,
    index_vault,
    load_notes,
    main,
    parse_frontmatter,
)
"""

#: Literal import block from src/navi_drift.py -- relative-import-free but
#: exercises a ``from src import X`` form (module attribute of a package).
NAVI_DRIFT_IMPORTS = """from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

try:
    from src import navi_query
    from src.graph_freshness import check_freshness
    from src.telemetry import emit_event
except ImportError:  # pragma: no cover - direct-invocation fallback
    from navi_query import check_freshness  # type: ignore[no-redef]
    from telemetry import emit_event  # type: ignore[no-redef]
"""


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _tree(tmp_path: Path) -> Path:
    """Build a small repo and return its root."""
    repo = tmp_path / "repo"
    _write(repo, "src/__init__.py", "")
    _write(repo, "src/_vault.py", "DEFAULT_VAULT = None\n")
    _write(repo, "src/telemetry.py", "def emit_event(*a, **k):\n    pass\n")
    _write(repo, "src/vault_links.py", "def extract_links(*a, **k):\n    pass\n")
    _write(repo, "src/vault_resolve.py", "def resolve_vault_arg(*a, **k):\n    pass\n")
    _write(repo, "src/vault_search.py", "def parse_tags(*a, **k):\n    pass\n")
    _write(
        repo,
        "src/workspace.py",
        "def resolve_default_telemetry_path(*a, **k):\n    pass\n",
    )
    _write(repo, "src/graph_freshness.py", "def check_freshness(*a, **k):\n    pass\n")
    _write(repo, "src/vault_graph.py", VAULT_GRAPH_IMPORTS)
    _write(repo, "src/navi_query.py", NAVI_QUERY_IMPORTS)
    _write(repo, "src/navi_drift.py", NAVI_DRIFT_IMPORTS)
    _write(repo, "tests/test_vault_graph.py", TEST_VAULT_GRAPH_IMPORTS)
    return repo


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A fresh small repo for one test."""
    return _tree(tmp_path)


def _files(repo: Path) -> dict[str, str]:
    return load_python_files(repo)


# --- Node building -------------------------------------------------------------


def test_node_identity_is_repo_relpath(repo):
    graph = build_code_graph(_files(repo))
    ids = [node["id"] for node in graph["nodes"]]
    assert "src/vault_graph.py" in ids
    assert "tests/test_vault_graph.py" in ids


def test_node_kind_module_vs_test(repo):
    graph = build_code_graph(_files(repo))
    by_id = {node["id"]: node for node in graph["nodes"]}
    assert by_id["src/vault_graph.py"]["kind"] == "module"
    assert by_id["tests/test_vault_graph.py"]["kind"] == "test"


def test_node_module_dotted_name(repo):
    graph = build_code_graph(_files(repo))
    by_id = {node["id"]: node for node in graph["nodes"]}
    assert by_id["src/vault_graph.py"]["module"] == "src.vault_graph"
    assert by_id["tests/test_vault_graph.py"]["module"] == "tests.test_vault_graph"


def test_nodes_sorted_by_id(repo):
    graph = build_code_graph(_files(repo))
    ids = [node["id"] for node in graph["nodes"]]
    assert ids == sorted(ids)


def test_non_python_files_excluded(repo):
    _write(repo, "src/notes.md", "# not code\n")
    _write(repo, "src/script.txt", "not code\n")
    graph = build_code_graph(_files(repo))
    ids = [node["id"] for node in graph["nodes"]]
    assert "src/notes.md" not in ids
    assert "src/script.txt" not in ids


# --- Import edges --------------------------------------------------------------


def test_import_edge_resolves_to_repo_file(repo):
    graph = build_code_graph(_files(repo))
    edges = [
        e
        for e in graph["edges"]
        if e["from"] == "src/navi_query.py" and e["kind"] == "import"
    ]
    by_target = {e["target"]: e for e in edges}
    assert by_target["src.vault_graph"]["to"] == "src/vault_graph.py"
    assert by_target["src.vault_graph"]["provenance"] == "EXTRACTED"


def test_import_edge_from_package_attribute(repo):
    graph = build_code_graph(_files(repo))
    edges = [
        e
        for e in graph["edges"]
        if e["from"] == "src/navi_drift.py" and e["kind"] == "import"
    ]
    by_target = {e["target"]: e for e in edges}
    assert by_target["src.navi_query"]["to"] == "src/navi_query.py"


def test_test_covers_edge_kind(repo):
    graph = build_code_graph(_files(repo))
    covers = [
        e
        for e in graph["edges"]
        if e["from"] == "tests/test_vault_graph.py" and e["kind"] == "test-covers"
    ]
    assert any(e["to"] == "src/vault_graph.py" for e in covers)
    assert all(e["provenance"] == "EXTRACTED" for e in covers)


def test_test_importing_test_is_import_kind(repo):
    _write(repo, "tests/helpers.py", "def helper():\n    pass\n")
    _write(
        repo,
        "tests/test_helpers.py",
        "from tests.helpers import helper\n",
    )
    graph = build_code_graph(_files(repo))
    edges = [e for e in graph["edges"] if e["from"] == "tests/test_helpers.py"]
    assert len(edges) == 1
    assert edges[0]["kind"] == "import"
    assert edges[0]["to"] == "tests/helpers.py"


def test_external_imports_dropped(repo):
    graph = build_code_graph(_files(repo))
    targets = {e["target"] for e in graph["edges"]}
    assert "argparse" not in targets
    assert "json" not in targets
    assert "pytest" not in targets
    assert "_vault" not in targets


def test_relative_import_resolves(repo):
    _write(repo, "src/pkg/__init__.py", "")
    _write(repo, "src/pkg/mod.py", "from . import sibling\n")
    _write(repo, "src/pkg/sibling.py", "def s():\n    pass\n")
    graph = build_code_graph(_files(repo))
    edges = [e for e in graph["edges"] if e["from"] == "src/pkg/mod.py"]
    assert len(edges) == 1
    assert edges[0]["to"] == "src/pkg/sibling.py"
    assert edges[0]["target"] == "src.pkg.sibling"


def test_edges_sorted_stably(repo):
    graph = build_code_graph(_files(repo))
    edges = [(e["from"], e["to"], e["kind"], e["target"]) for e in graph["edges"]]
    assert edges == sorted(edges)


def test_all_edges_extracted(repo):
    graph = build_code_graph(_files(repo))
    assert graph["edges"]
    assert all(edge["provenance"] == "EXTRACTED" for edge in graph["edges"])


# --- Determinism ---------------------------------------------------------------


def test_index_twice_is_byte_identical(tmp_path):
    repo = _tree(tmp_path)
    first = index_code(repo, out=tmp_path / "a.json", telemetry=None)
    second = index_code(repo, out=tmp_path / "b.json", telemetry=None)
    assert first == second
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()


def test_graph_has_no_timestamp(repo):
    graph = build_code_graph(_files(repo))
    assert "timestamp" not in json.dumps(graph)


def test_rebuild_after_delete_is_identical(tmp_path):
    repo = _tree(tmp_path)
    out = tmp_path / "code_graph.json"
    index_code(repo, out=out, telemetry=None)
    original = out.read_bytes()
    out.unlink()
    index_code(repo, out=out, telemetry=None)
    assert out.read_bytes() == original


def test_hash_is_stable(tmp_path):
    repo = _tree(tmp_path)
    out = tmp_path / "code_graph.json"
    index_code(repo, out=out, telemetry=None)
    h1 = hashlib.sha256(out.read_bytes()).hexdigest()
    out.unlink()
    index_code(repo, out=out, telemetry=None)
    assert hashlib.sha256(out.read_bytes()).hexdigest() == h1


# --- Summary / counts ----------------------------------------------------------


def test_summary_counts_match_build(repo):
    graph = build_code_graph(_files(repo))
    summary = graph["summary"]
    assert summary["nodes"] == len(graph["nodes"])
    assert summary["edges"] == len(graph["edges"])
    assert summary["edges_extracted"] == summary["edges"]
    assert summary["edges_inferred"] == 0


# --- Telemetry -----------------------------------------------------------------


def test_telemetry_emits_started_and_finished(tmp_path):
    repo = _tree(tmp_path)
    log = tmp_path / "telemetry.jsonl"
    index_code(repo, out=tmp_path / "code_graph.json", telemetry=log)
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    started = json.loads(lines[0])
    finished = json.loads(lines[1])
    assert started["event_type"] == "graph_index_started"
    assert finished["event_type"] == "graph_index_finished"
    payload = finished["payload"]
    assert payload["nodes"] > 0
    assert payload["edges"] >= 0
    assert payload["edges_inferred"] == 0


def test_telemetry_none_writes_nothing(tmp_path):
    repo = _tree(tmp_path)
    log = tmp_path / "telemetry.jsonl"
    index_code(repo, out=tmp_path / "code_graph.json", telemetry=None)
    assert not log.exists()


# --- Errors --------------------------------------------------------------------


def test_missing_root_is_error(tmp_path, capsys):
    missing = tmp_path / "missing"
    code = main(["--root", str(missing)])
    assert code != 0
    assert "does not exist" in capsys.readouterr().err


def test_root_as_file_is_error(tmp_path, capsys):
    f = tmp_path / "file"
    f.write_text("x", encoding="utf-8")
    code = main(["--root", str(f)])
    assert code != 0
    assert "not a directory" in capsys.readouterr().err


def test_max_nodes_budget_is_explicit_error(tmp_path):
    repo = _tree(tmp_path)
    with pytest.raises(ValueError, match="budget exceeded"):
        index_code(repo, out=tmp_path / "code_graph.json", telemetry=None, max_nodes=1)


# --- Help / CLI ----------------------------------------------------------------


def test_cli_default_output_path(tmp_path):
    repo = _tree(tmp_path)
    index_code(repo, out=None, telemetry=None)
    assert (repo / ".frankenbrain" / "code_graph.json").is_file()


# --- Call graph nodes, edges, and CLI queries (D112) ---------------------------


def _call_repo(tmp_path: Path) -> Path:
    """Build a small repo exercising functions, methods, and direct/dynamic calls."""
    repo = tmp_path / "call_repo"
    _write(repo, "src/__init__.py", "")
    _write(
        repo,
        "src/core.py",
        """def leaf():
    return 1


def same_mod_caller():
    return leaf()
""",
    )
    _write(
        repo,
        "src/mod_alias.py",
        """import json
import src.core as core_alias
import src.core
from src import core


def via_alias():
    return core_alias.leaf()


def via_dotted():
    return src.core.leaf()


def via_pkg_import():
    return core.leaf()


def dynamic_only(obj, leaf):
    obj.leaf()
    getattr(core_alias, "leaf")()
    json.dumps({})
    return leaf()
""",
    )
    _write(
        repo,
        "src/from_caller.py",
        """from src.core import leaf
from src.core import same_mod_caller as smc


def from_direct():
    return leaf()


def from_aliased():
    return smc()


class Worker:
    def run(self):
        self.helper()
        return leaf()

    def helper(self):
        return 42
""",
    )
    return repo


def test_function_and_method_nodes_linked_to_module(tmp_path):
    repo = _call_repo(tmp_path)
    graph = build_code_graph(_files(repo))
    by_id = {node["id"]: node for node in graph["nodes"]}

    assert by_id["src.core:leaf"] == {
        "id": "src.core:leaf",
        "module": "src.core",
        "name": "leaf",
        "file": "src/core.py",
        "kind": "function",
    }
    assert by_id["src.from_caller:Worker.run"] == {
        "id": "src.from_caller:Worker.run",
        "module": "src.from_caller",
        "name": "Worker.run",
        "file": "src/from_caller.py",
        "kind": "method",
    }
    assert by_id["src.from_caller:Worker.helper"]["kind"] == "method"

    defines = {(e["from"], e["to"]) for e in graph["edges"] if e["kind"] == "defines"}
    assert ("src/core.py", "src.core:leaf") in defines
    assert ("src/from_caller.py", "src.from_caller:Worker.run") in defines
    assert ("src/from_caller.py", "src.from_caller:Worker.helper") in defines


def test_direct_same_module_call_edge(tmp_path):
    repo = _call_repo(tmp_path)
    graph = build_code_graph(_files(repo))
    calls = {(e["from"], e["to"]) for e in graph["edges"] if e["kind"] == "calls"}
    assert ("src.core:same_mod_caller", "src.core:leaf") in calls


def test_imported_module_call_edges(tmp_path):
    repo = _call_repo(tmp_path)
    graph = build_code_graph(_files(repo))
    calls = {(e["from"], e["to"]) for e in graph["edges"] if e["kind"] == "calls"}
    assert ("src.mod_alias:via_alias", "src.core:leaf") in calls
    assert ("src.mod_alias:via_dotted", "src.core:leaf") in calls
    assert ("src.mod_alias:via_pkg_import", "src.core:leaf") in calls


def test_from_import_call_edges_and_method_caller(tmp_path):
    repo = _call_repo(tmp_path)
    graph = build_code_graph(_files(repo))
    calls = {(e["from"], e["to"]) for e in graph["edges"] if e["kind"] == "calls"}
    assert ("src.from_caller:from_direct", "src.core:leaf") in calls
    assert ("src.from_caller:from_aliased", "src.core:same_mod_caller") in calls
    assert ("src.from_caller:Worker.run", "src.core:leaf") in calls


def test_dynamic_and_object_attribute_calls_skipped(tmp_path):
    repo = _call_repo(tmp_path)
    graph = build_code_graph(_files(repo))
    calls = [e for e in graph["edges"] if e["kind"] == "calls"]
    assert all(e["provenance"] == "EXTRACTED" for e in calls)
    assert graph["summary"]["edges_inferred"] == 0

    # dynamic_only calls obj.leaf(), getattr(...)(), json.dumps(), and shadowed param leaf().
    assert not any(e["from"] == "src.mod_alias:dynamic_only" for e in calls)
    # Worker.run calls self.helper() (object attribute call) -> skipped.
    assert not any(
        e["from"] == "src.from_caller:Worker.run"
        and e["to"] == "src.from_caller:Worker.helper"
        for e in calls
    )


def test_cli_callers_and_callees_output(tmp_path, capsys):
    repo = _call_repo(tmp_path)

    code = main(["--root", str(repo), "--callers", "leaf"])
    assert code == 0
    callers_doc = json.loads(capsys.readouterr().out)
    assert callers_doc["direction"] == "callers"
    assert callers_doc["matched_nodes"] == ["src.core:leaf"]
    caller_ids = [item["caller"] for item in callers_doc["callers"]]
    assert caller_ids == [
        "src.core:same_mod_caller",
        "src.from_caller:Worker.run",
        "src.from_caller:from_direct",
        "src.mod_alias:via_alias",
        "src.mod_alias:via_dotted",
        "src.mod_alias:via_pkg_import",
    ]
    # Querying does not write code_graph.json.
    assert not (repo / ".frankenbrain" / "code_graph.json").exists()

    code = main(["--root", str(repo), "--callees", "src.from_caller:Worker.run"])
    assert code == 0
    callees_doc = json.loads(capsys.readouterr().out)
    assert callees_doc["direction"] == "callees"
    assert callees_doc["matched_nodes"] == ["src.from_caller:Worker.run"]
    assert callees_doc["callees"] == [
        {
            "callee": "src.core:leaf",
            "caller": "src.from_caller:Worker.run",
            "file": "src/core.py",
            "kind": "function",
            "module": "src.core",
        }
    ]


def test_query_helpers_match_by_name_and_full_id(tmp_path):
    repo = _call_repo(tmp_path)
    graph = build_code_graph(_files(repo))

    by_id = query_callers(graph, "src.core:same_mod_caller")
    assert [c["caller"] for c in by_id["callers"]] == ["src.from_caller:from_aliased"]

    by_method_name = query_callees(graph, "Worker.run")
    assert [c["callee"] for c in by_method_name["callees"]] == ["src.core:leaf"]

    missing = query_callers(graph, "does_not_exist")
    assert missing["matched_nodes"] == []
    assert missing["callers"] == []


def _shadow_repo(tmp_path: Path, caller_source: str) -> Path:
    repo = tmp_path / "shadow_repo"
    _write(repo, "src/__init__.py", "")
    _write(repo, "src/a.py", "def helper():\n    return 1\n")
    _write(repo, "src/b.py", "def helper():\n    return 2\n")
    _write(repo, "src/caller.py", caller_source)
    return repo


def _calls_from(graph, caller: str):
    return [
        (e["from"], e["to"])
        for e in graph["edges"]
        if e["kind"] == "calls" and e["from"] == caller
    ]


def test_shadow_assign_rebinding_no_false_call(tmp_path):
    repo = _shadow_repo(
        tmp_path,
        "from src.a import helper\n\n\n"
        "def make():\n    return helper\n\n\n"
        "def caller():\n    helper = make()\n    return helper()\n",
    )
    graph = build_code_graph(_files(repo))
    assert ("src.caller:caller", "src.a:helper") not in _calls_from(
        graph, "src.caller:caller"
    )
    assert _calls_from(graph, "src.caller:caller") == [
        ("src.caller:caller", "src.caller:make")
    ]


def test_shadow_comprehension_target_no_false_call(tmp_path):
    repo = _shadow_repo(
        tmp_path,
        "from src.a import helper\n\n\n"
        "def caller(fns):\n    return [helper() for helper in fns]\n",
    )
    graph = build_code_graph(_files(repo))
    assert _calls_from(graph, "src.caller:caller") == []


def test_shadow_with_as_no_false_call(tmp_path):
    repo = _shadow_repo(
        tmp_path,
        "from src.a import helper\n\n\n"
        "def caller(p):\n    with open(p) as helper:\n        return helper()\n",
    )
    graph = build_code_graph(_files(repo))
    assert _calls_from(graph, "src.caller:caller") == []


def test_shadow_local_unresolved_import_no_false_call(tmp_path):
    repo = _shadow_repo(
        tmp_path,
        "from src.a import helper\n\n\n"
        "def caller():\n    import os.path as helper\n    return helper()\n",
    )
    graph = build_code_graph(_files(repo))
    assert _calls_from(graph, "src.caller:caller") == []


def test_shadow_lambda_argument_no_false_call(tmp_path):
    repo = _shadow_repo(
        tmp_path,
        "from src.a import helper\n\n\n"
        "def caller():\n    return (lambda helper: helper())(1)\n",
    )
    graph = build_code_graph(_files(repo))
    assert _calls_from(graph, "src.caller:caller") == []


def test_shadow_walrus_no_false_call(tmp_path):
    repo = _shadow_repo(
        tmp_path,
        "from src.a import helper\n\n\n"
        "def make():\n    return helper\n\n\n"
        "def caller():\n    value = (helper := make())\n    return helper()\n",
    )
    graph = build_code_graph(_files(repo))
    assert _calls_from(graph, "src.caller:caller") == [
        ("src.caller:caller", "src.caller:make")
    ]


def test_shadow_for_except_and_augassign_no_false_call(tmp_path):
    repo = _shadow_repo(
        tmp_path,
        "from src.a import helper\n\n\n"
        "def caller(items):\n"
        "    for helper in items:\n"
        "        helper()\n"
        "    try:\n"
        "        pass\n"
        "    except Exception as helper:\n"
        "        helper()\n",
    )
    graph = build_code_graph(_files(repo))
    assert _calls_from(graph, "src.caller:caller") == []


def test_local_resolved_import_rebinds_to_other_module(tmp_path):
    repo = _shadow_repo(
        tmp_path,
        "from src.a import helper\n\n\n"
        "def caller():\n    from src.b import helper\n    return helper()\n",
    )
    graph = build_code_graph(_files(repo))
    assert _calls_from(graph, "src.caller:caller") == [
        ("src.caller:caller", "src.b:helper")
    ]


def test_load_python_files_inside_dot_parent_dir(tmp_path):
    worktree = tmp_path / ".claude" / "worktrees" / "repo"
    _write(worktree, "src/a.py", "def f():\n    return 1\n")
    _write(worktree, "src/.hidden/b.py", "def g():\n    return 2\n")
    files = load_python_files(worktree)
    assert "src/a.py" in files
    assert "src/.hidden/b.py" not in files


def test_global_reassignment_drops_false_call_edge_but_read_keeps_edge():
    files = {
        "src/mod.py": (
            "def target():\n"
            "    return 1\n\n"
            "def other():\n"
            "    return 2\n\n"
            "def rebinds_global():\n"
            "    global target\n"
            "    target = other\n"
            "    return target()\n\n"
            "def reads_global():\n"
            "    global target\n"
            "    return target()\n"
        )
    }
    graph = build_code_graph(files)
    call_edges = {(e["from"], e["to"]) for e in graph["edges"] if e["kind"] == "calls"}
    assert ("src.mod:rebinds_global", "src.mod:target") not in call_edges
    assert ("src.mod:reads_global", "src.mod:target") in call_edges
