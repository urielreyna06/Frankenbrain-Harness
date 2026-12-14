"""Checks for the local roadmap's task authority and manual states."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from src import esbk_roadmap as roadmap


@pytest.fixture
def task_sources(tmp_path, monkeypatch):
    task_file = tmp_path / "tasks.md"
    task_file.write_text(
        "- [x] T001 [US1] D001 — Cerrada con evidencia.\n"
        "- [ ] T002 [US1] D002 — Pendiente de decisión.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(roadmap, "TASKS", task_file)
    monkeypatch.setattr(roadmap, "STATUS", tmp_path / "status.json")
    return tmp_path


def test_checked_task_is_done_even_with_stale_manual_status(task_sources):
    roadmap.STATUS.write_text('{"D001": "En proceso"}', encoding="utf-8")

    items = roadmap.tasks()

    assert [(item["id"], item["column"]) for item in items] == [
        ("D001", "Done"),
        ("D002", "Backlog"),
    ]


def test_manual_move_persists_without_changing_source(task_sources):
    original = roadmap.TASKS.read_text(encoding="utf-8")

    roadmap.set_status("D002", "Bloqueado")

    assert json.loads(roadmap.STATUS.read_text(encoding="utf-8")) == {
        "D002": "Bloqueado"
    }
    assert roadmap.tasks()[1]["column"] == "Bloqueado"
    assert roadmap.TASKS.read_text(encoding="utf-8") == original


@pytest.mark.parametrize(
    "task_id,column",
    [("D002", "Done"), ("D001", "En proceso"), ("D999", "Backlog")],
)
def test_invalid_or_unevidenced_moves_are_rejected(task_sources, task_id, column):
    with pytest.raises(ValueError):
        roadmap.set_status(task_id, column)
    assert not roadmap.STATUS.exists()


@pytest.mark.parametrize("column", ["inventado", "Done"])
def test_status_file_rejects_unknown_values(task_sources, column):
    roadmap.STATUS.write_text(json.dumps({"D002": column}), encoding="utf-8")

    with pytest.raises(ValueError, match="status.json inválido"):
        roadmap.tasks()


def test_harvest_reads_verdict_and_scope_from_review(tmp_path, monkeypatch):
    review_dir = tmp_path / "reviews"
    review_dir.mkdir()
    (review_dir / "vendor-donor.md").write_text(
        "# D020 — Donante\n"
        "## Cambios en las áreas pedidas por tasks.md\n"
        "- Hooks de seguridad evaluados.\n"
        "## Veredicto y por qué\n"
        "Reference. La importación masiva no se justifica.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(roadmap, "REVIEWS", review_dir)
    monkeypatch.setattr(
        roadmap,
        "read_note",
        lambda *args: json.dumps(
            {
                "pieces": [
                    {
                        "id": "installed-donor",
                        "source": {"repo": "github.com/vendor/donor"},
                        "harvest": {"local_path": "plugins/donor"},
                    },
                    {
                        "id": "donor-skill",
                        "source": {"repo": "github.com/vendor/donor"},
                        "harvest": {"local_path": "skills/donor"},
                    },
                    {"id": "other", "source": {"repo": None}},
                ]
            }
        ),
    )

    row = roadmap.harvest()[0]

    assert row["verdict"] == "Reference"
    assert row["extracted"] == "Hooks de seguridad evaluados."
    assert "importación masiva" in row["reason"]
    assert row["local"] == "plugins/donor; skills/donor"


def test_concurrent_moves_preserve_both_cards(task_sources, monkeypatch):
    roadmap.TASKS.write_text(
        roadmap.TASKS.read_text(encoding="utf-8")
        + "- [ ] T003 [US1] D003 — Otra tarea pendiente.\n",
        encoding="utf-8",
    )
    original = roadmap.load_status

    def slow_read():
        result = original()
        time.sleep(0.02)
        return result

    monkeypatch.setattr(roadmap, "load_status", slow_read)
    start = threading.Barrier(2)

    def move(task_id, column):
        start.wait(timeout=2)
        roadmap.set_status(task_id, column)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(move, "D002", "Bloqueado")
        second = executor.submit(move, "D003", "En proceso")
        second.result(timeout=3)
        first.result(timeout=3)

    assert roadmap.load_status() == {"D002": "Bloqueado", "D003": "En proceso"}


def test_status_endpoint_rejects_foreign_origin(task_sources):
    server = ThreadingHTTPServer(("127.0.0.1", 0), roadmap.RoadmapHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        request = Request(
            f"http://127.0.0.1:{server.server_port}/status",
            data=b'{"id":"D002","column":"En proceso"}',
            headers={
                "Content-Type": "application/json",
                "Origin": "https://example.com",
            },
            method="POST",
        )
        with pytest.raises(HTTPError) as error:
            urlopen(request, timeout=2)
        assert error.value.code == 403
        assert not roadmap.STATUS.exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_status_endpoint_accepts_local_move(task_sources):
    server = ThreadingHTTPServer(("127.0.0.1", 0), roadmap.RoadmapHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/status"
        request = Request(
            url,
            data=b'{"id":"D002","column":"En proceso"}',
            headers={
                "Content-Type": "application/json",
                "Origin": url.removesuffix("/status"),
            },
            method="POST",
        )
        with urlopen(request, timeout=2) as response:
            assert response.status == 204
        assert roadmap.tasks()[1]["column"] == "En proceso"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_session_pack_route_uses_vault_bridge(monkeypatch):
    seen = []

    def fake_read(vault, path):
        seen.append((vault, path))
        return "desde bridge"

    monkeypatch.setattr(roadmap, "read_note", fake_read)
    server = ThreadingHTTPServer(("127.0.0.1", 0), roadmap.RoadmapHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/file/vault/00_System/session-pack.md"
        with urlopen(url, timeout=2) as response:
            assert response.read().decode("utf-8") == "desde bridge"
        assert seen == [(roadmap.VAULT, "00_System/session-pack.md")]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


MANIFEST = {
    "schema_version": "1",
    "pieces": [
        {
            "id": "donor-plugin",
            "kind": "plugin",
            "source": {"repo": "github.com/vendor/donor"},
            "harvest": {"local_path": "plugins/donor", "status": "D020 Reference"},
            "provenance_gap": False,
        },
        {
            "id": "donor-skill",
            "kind": "skill",
            "source": {"repo": "github.com/vendor/donor"},
            "harvest": {
                "local_path": None,
                "status": "INTEGRATE recomendado",
                "adopted": "2026-05-31",
            },
            "provenance_gap": True,
        },
        {
            "id": "local-agent",
            "kind": "agent",
            "source": {},
            "harvest": {"local_path": "agents/x.md"},
            "provenance_gap": False,
        },
    ],
}


@pytest.fixture
def arch_sources(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "hooks").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "hooks/hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash|Edit",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": 'bash "${CLAUDE_PLUGIN_ROOT}/hooks/hardstop" claude',
                                    "timeout": 10,
                                }
                            ],
                        }
                    ],
                    "PostToolUse": [
                        {
                            "matcher": "Skill",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "PYTHONPATH=x python3 -m src.skill_usage_hook",
                                }
                            ],
                        }
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    (root / "hooks/codex-hooks.json").write_text(
        '{"hooks": {"Stop": [{"hooks": [{"command": "bash \\"$PLUGIN_ROOT/hooks/ci-check\\""}]}]}}',
        encoding="utf-8",
    )
    (root / "src/__init__.py").write_text("", encoding="utf-8")
    (root / "src/alpha.py").write_text(
        '"""Alpha bridge.\n\nMore."""\n', encoding="utf-8"
    )
    (root / "src/broken.py").write_text("def (:\n", encoding="utf-8")
    (root / "SOUL.md").write_text(
        "## 2. Core principles\n\n### P1 — Reuse\nDon't rebuild. Harvest first.\n\n"
        "### P2 — Integrate\nPrefer integration over invention.\n\n## 3. Next\n",
        encoding="utf-8",
    )
    (root / "AGENTS.md").write_text(
        "## Safety and scope (hard limits)\n\n- Never edit .venv. Really.\n"
        "- Never run rm -rf: ever.\n\n## How to verify\n- not a limit\n",
        encoding="utf-8",
    )
    notes = {
        "10_Specs/arquitectura/harvest-manifest.json": json.dumps(MANIFEST),
        "30_Skills/skills-index.md": (
            "## Skill Bridges\n| `no-skill` | x |\n"
            "## Skills (`x`)\n\n| Skill | Fires when |\n|---|---|\n"
            "| `council` | Many paths |\n"
        ),
        "30_Skills/agents-index.md": (
            "## Operators\n\n| Agent | Reads | Role here |\n| --- | --- | --- |\n"
            "| Claude Code | `CLAUDE.md` | Primary editor. |\n\n"
            "## Workspace Agents\n\n| Agent | Role | When it fires | Spec |\n"
            "| --- | --- | --- | --- |\n| `coder` | Implements | A task exists | x |\n\n"
            "## Design\n| `ghost` | no | no | no |\n"
        ),
    }

    def fake_read(vault, relative):
        if relative not in notes:
            raise FileNotFoundError(relative)
        return notes[relative]

    monkeypatch.setattr(roadmap, "ROOT", root)
    monkeypatch.setattr(roadmap, "read_note", fake_read)
    monkeypatch.setattr(roadmap, "INBOX", tmp_path / "inbox.jsonl")
    return root


def test_architecture_structure_and_live_sections(arch_sources):
    data = roadmap.architecture()

    assert set(data) == {
        "generated",
        "principles",
        "hard_limits",
        "harvest",
        "ip_ledger",
        "bridges",
        "skills",
        "agents",
        "operators",
        "hooks",
        "learning_inbox",
        "upstreams",
        "sources",
    }
    assert [(p["id"], p["summary"]) for p in data["principles"]] == [
        ("P1", "Don't rebuild."),
        ("P2", "Prefer integration over invention."),
    ]
    assert data["hard_limits"] == ["Never edit .venv.", "Never run rm -rf: ever."]
    assert [s["name"] for s in data["skills"]] == ["council"]
    assert [a["name"] for a in data["agents"]] == ["coder"]
    assert data["operators"] == [{"name": "Claude Code", "role": "Primary editor."}]
    assert data["bridges"] == [
        {"name": "alpha", "doc": "Alpha bridge."},
        {"name": "broken", "doc": ""},
    ]
    json.dumps(data)


def test_architecture_harvest_counts_from_manifest(arch_sources):
    harvest = roadmap.architecture()["harvest"]

    assert harvest["total"] == 3
    assert harvest["repos"] == 1
    assert harvest["by_verdict"] == {"Integrate": 1, "Reference": 1, "Sin veredicto": 1}
    assert harvest["by_kind"] == {"agent": 1, "plugin": 1, "skill": 1}
    assert harvest["adopted"] == 1
    assert harvest["provenance_gaps"] == 1
    assert harvest["pieces"][0] == {
        "id": "donor-plugin",
        "kind": "plugin",
        "repo": "vendor/donor",
        "verdict": "Reference",
        "local": "plugins/donor",
        "adopted": None,
        "gap": False,
    }


def test_harvest_summary_prefers_explicit_verdict_then_falls_back():
    manifest = {
        "pieces": [
            {  # explicit verdict wins over a conflicting status text
                "id": "explicit",
                "kind": "skill",
                "verdict": "Adapt",
                "harvest": {"status": "D020 Reference"},
            },
            {  # no field: derived from status text
                "id": "legacy",
                "kind": "skill",
                "harvest": {"status": "D029 Skip"},
            },
            {  # explicit null: Sin veredicto even if the text names one
                "id": "unknown",
                "kind": "skill",
                "verdict": None,
                "verdict_note": "sin evidencia",
                "harvest": {"status": "INTEGRATE recomendado"},
            },
        ]
    }
    summary = roadmap.harvest_summary(json.dumps(manifest))

    assert {row["id"]: row["verdict"] for row in summary["pieces"]} == {
        "explicit": "Adapt",
        "legacy": "Skip",
        "unknown": "Sin veredicto",
    }
    assert summary["by_verdict"] == {"Adapt": 1, "Sin veredicto": 1, "Skip": 1}


def test_architecture_reads_hooks_from_plugin_files(arch_sources):
    hooks = roadmap.architecture()["hooks"]

    assert hooks["claude"] == [
        {
            "event": "PreToolUse",
            "matcher": "Bash|Edit",
            "command": "hooks/hardstop claude",
            "timeout": 10,
        },
        {
            "event": "PostToolUse",
            "matcher": "Skill",
            "command": "src.skill_usage_hook",
            "timeout": None,
        },
    ]
    assert [(h["event"], h["command"]) for h in hooks["codex"]] == [
        ("Stop", "hooks/ci-check")
    ]


def test_architecture_counts_pending_learnings(arch_sources):
    assert roadmap.architecture()["learning_inbox"]["pending"] is None
    roadmap.INBOX.write_text(
        '{"status":"pending"}\n\n{"status":"pending"}\n'
        '{"status":"accepted"}\n{"status":"rejected"}\nnot json\n',
        encoding="utf-8",
    )

    inbox = roadmap.architecture()["learning_inbox"]

    # Only status == "pending" counts, as in learning_capture.pending().
    assert (inbox["exists"], inbox["pending"]) == (True, 2)


def test_architecture_upstreams_reads_latest_report(arch_sources):
    assert roadmap.architecture()["upstreams"] == {
        "available": False,
        "date": None,
        "pending": None,
    }
    folder = arch_sources / "docs/healthchecks/upstreams"
    folder.mkdir(parents=True)
    (folder / "2026-12-01.json").write_text(
        json.dumps({"counts": {"lista": 9}}), encoding="utf-8"
    )
    (folder / "2026-12-05.json").write_text(
        json.dumps({"counts": {"lista": 2, "revisar": 1, "detenida": 4}}),
        encoding="utf-8",
    )

    # Latest file by date; pending = lista + revisar only.
    assert roadmap.architecture()["upstreams"] == {
        "available": True,
        "date": "2026-12-05",
        "pending": 3,
    }

    (folder / "2026-12-06.json").write_text("not json", encoding="utf-8")
    assert roadmap.architecture()["upstreams"]["available"] is False


def test_pulse_shows_upstream_figure_only_when_available():
    html = (roadmap.ROOT / "docs/esbk-roadmap/index.html").read_text(encoding="utf-8")

    assert "actualizaciones por revisar" in html
    assert "up&&up.available" in html


def test_architecture_tolerates_missing_sources(tmp_path, monkeypatch):
    def missing(*args):
        raise FileNotFoundError("ausente")

    monkeypatch.setattr(roadmap, "ROOT", tmp_path)
    monkeypatch.setattr(roadmap, "read_note", missing)
    monkeypatch.setattr(roadmap, "INBOX", tmp_path / "nope.jsonl")

    data = roadmap.architecture()

    assert data["principles"] == data["hard_limits"] == data["bridges"] == []
    assert data["skills"] == data["agents"] == data["operators"] == []
    assert data["hooks"] == {"claude": [], "codex": []}
    assert data["harvest"]["total"] == 0 and data["harvest"]["pieces"] == []
    assert data["learning_inbox"]["exists"] is False


def test_data_json_includes_architecture(task_sources, arch_sources, monkeypatch):
    monkeypatch.setattr(roadmap, "harvest", lambda: [])
    server = ThreadingHTTPServer(("127.0.0.1", 0), roadmap.RoadmapHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/data.json"
        with urlopen(url, timeout=5) as response:
            payload = json.loads(response.read())
        assert payload["architecture"]["harvest"]["total"] == 3
        assert payload["architecture"]["ip_ledger"]["available"] is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


LEDGER = {
    "schema_version": "1",
    "ips": [
        {
            "id": "n/IP-1",
            "harvest_note": "vault/10_Specs/arquitectura/n.md",
            "repo": "o/a",
            "title": "uno",
            "status": "implemented",
            "evidence": ["abc1234"],
            "notes": "",
        },
        {
            "id": "n/IP-2",
            "harvest_note": "vault/10_Specs/arquitectura/n.md",
            "repo": "o/b",
            "title": "dos",
            "status": "pending",
            "evidence": [],
            "notes": "sin evidencia verificable",
        },
    ],
}


def test_architecture_ip_ledger_counts_by_status_and_repo(arch_sources, monkeypatch):
    original = roadmap.read_note

    def with_ledger(vault, relative):
        if relative == "10_Specs/arquitectura/harvest-ip-ledger.json":
            return json.dumps(LEDGER)
        return original(vault, relative)

    monkeypatch.setattr(roadmap, "read_note", with_ledger)
    ledger = roadmap.architecture()["ip_ledger"]

    assert ledger["available"] is True and ledger["total"] == 2
    assert ledger["by_status"]["implemented"] == 1
    assert ledger["by_status"]["pending"] == 1
    assert ledger["by_repo"] == {"o/a": {"implemented": 1}, "o/b": {"pending": 1}}
    assert ledger["repos_with_harvest_note"] == 2
    assert ledger["notes_with_harvest"] == 1
    assert ledger["ips"][0]["evidence"] == ["abc1234"]


def test_architecture_ip_ledger_tolerates_missing_or_invalid_file(arch_sources):
    missing = roadmap.architecture()["ip_ledger"]
    assert missing["available"] is False and missing["ips"] == []
    assert roadmap.ip_ledger_summary("{not json")["available"] is False
    unevidenced = json.dumps(
        {"schema_version": "1", "ips": [{**LEDGER["ips"][0], "evidence": []}]}
    )
    assert roadmap.ip_ledger_summary(unevidenced)["available"] is False


def test_harvest_summary_counts_one_repo_for_several_paths():
    import json as _json

    from src.esbk_roadmap import harvest_summary

    pieces = [
        {"id": "a", "source": {"repo": "github.com/Jwuthri/Tracely-ai"}},
        {"id": "b", "source": {"repo": "github.com/Jwuthri/Tracely-ai (sdk/)"}},
        {"id": "c", "source": {"repo": "github.com/jwuthri/tracely-ai.git"}},
        {"id": "d", "source": {"repo": "github.com/openbao/openbao"}},
    ]
    summary = harvest_summary(_json.dumps({"pieces": pieces}))
    assert summary["total"] == 4
    assert summary["repos"] == 2


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    path = tmp_path / "learning-inbox.jsonl"
    rows = [
        {
            "id": "aaa111",
            "created_at": "2026-12-01T10:00:00+00:00",
            "status": "pending",
            "regla": "Citar la fuente",
            "porque": "Evita cifras inventadas",
            "cita": "dame solo datos verificados",
            "tipo": "feedback",
            "evidence_ref": "C:\\Users\\x\\.claude\\projects\\p\\sess.jsonl:12",
        },
        {"id": "bbb222", "status": "accepted", "regla": "ya decidida"},
        {"id": "ccc333", "status": "pending", "regla": "Otra", "evidence_ref": None},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    monkeypatch.setattr(roadmap, "INBOX", path)
    monkeypatch.setenv("FBK_STATE_DIR", str(tmp_path))
    return path


def _post_learning(payload, content_type="application/json"):
    server = ThreadingHTTPServer(("127.0.0.1", 0), roadmap.RoadmapHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        request = Request(
            f"{base}/learning",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": content_type, "Origin": base},
            method="POST",
        )
        try:
            with urlopen(request, timeout=2) as response:
                return response.status
        except HTTPError as error:
            return error.code
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _statuses(path):
    return {
        row["id"]: row["status"]
        for row in map(json.loads, path.read_text(encoding="utf-8").splitlines())
    }


@pytest.mark.parametrize("status", ["accepted", "rejected"])
def test_learning_endpoint_marks_and_persists(inbox, status):
    assert _post_learning({"id": "aaa111", "status": status}) == 200
    assert _statuses(inbox) == {
        "aaa111": status,
        "bbb222": "accepted",
        "ccc333": "pending",
    }


def test_learning_endpoint_rejects_invalid_status(inbox):
    assert _post_learning({"id": "aaa111", "status": "pending"}) == 400
    assert _post_learning({"id": "aaa111", "status": "x"}) == 400
    assert _post_learning({"id": "aaa111"}) == 400
    assert _statuses(inbox)["aaa111"] == "pending"


def test_learning_endpoint_unknown_id_is_404(inbox):
    before = inbox.read_text(encoding="utf-8")
    assert _post_learning({"id": "nope", "status": "accepted"}) == 404
    assert inbox.read_text(encoding="utf-8") == before


def test_learning_endpoint_requires_json_content_type(inbox):
    payload = {"id": "aaa111", "status": "accepted"}
    assert _post_learning(payload, content_type="text/plain") == 403
    assert _statuses(inbox)["aaa111"] == "pending"


def test_data_json_lists_pending_learnings_without_full_paths(
    task_sources, arch_sources, inbox
):
    items = roadmap.snapshot()["architecture"]["learning_inbox"]["items"]
    assert [i["id"] for i in items] == ["aaa111", "ccc333"]
    first = items[0]
    assert first["regla"] == "Citar la fuente"
    assert first["porque"] == "Evita cifras inventadas"
    assert first["cita"] == "dame solo datos verificados"
    assert first["evidencia"] == "sess.jsonl:12"
    assert "Users" not in json.dumps(items)
    assert items[1]["evidencia"] is None


def test_get_data_json_rejects_foreign_host_header(task_sources, arch_sources, inbox):
    """High #4 (review 2026-12-05): GET /data.json must block DNS-rebinding Host headers."""
    from http.client import HTTPConnection
    from threading import Thread

    server = roadmap.ThreadingHTTPServer(("127.0.0.1", 0), roadmap.RoadmapHandler)
    port = server.server_port
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=2)
        conn.putrequest("GET", "/data.json", skip_host=True)
        conn.putheader("Host", "evil.example:8765")
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status == 403
        conn.close()

        conn_ok = HTTPConnection("127.0.0.1", port, timeout=2)
        conn_ok.request("GET", "/data.json")
        resp_ok = conn_ok.getresponse()
        assert resp_ok.status == 200
        conn_ok.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
