"""Offline tests for src.upstream_apply (spec 015): the runner is injected."""

from __future__ import annotations

import json
from pathlib import Path

from src import upstream_apply as ua
from src.upstream_prepare import parse_pin, proposal

TODAY = "2026-12-05"


def _item(piece_id="graphifyy", verdict="lista", cur="1.0.0", new="1.1.0", flags=None):
    return {
        "id": piece_id,
        "repo": "o/r",
        "pin": cur,
        "current": cur,
        "latest": new,
        "verdict": verdict,
        "flags": flags or [],
        "proposal": proposal(piece_id, parse_pin(cur), new, "o/r", TODAY),
    }


def _setup(tmp_path: Path, items: list[dict]) -> Path:
    out = tmp_path / "upstreams"
    out.mkdir()
    (out / "2026-12-01.json").write_text(json.dumps({"items": []}), encoding="utf-8")
    (out / f"{TODAY}.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    return out


class FakeRunner:
    """Records argv; `graphify --version` reports the version in `state`."""

    def __init__(self, new_version="1.1.0", fail_ci=False):
        self.calls: list[list[str]] = []
        self.version = "1.0.0"
        self.new_version = new_version
        self.fail_ci = fail_ci

    def __call__(self, argv, cwd):
        self.calls.append(list(argv))
        joined = " ".join(argv)
        if argv[:3] == ["uv", "tool", "upgrade"]:
            self.version = self.new_version
            return 0, "upgraded"
        if argv[:4] == ["uv", "tool", "install", "--force"]:
            self.version = "1.0.0"
            return 0, "reinstalled"
        if "--version" in argv:
            return 0, f"graphify {self.version}"
        if "src.local_ci" in joined:
            return (1, "ci red") if self.fail_ci else (0, "ci green")
        return 0, ""


def _run(tmp_path, argv, items, runner=None):
    out = _setup(tmp_path, items)
    runner = runner or FakeRunner()
    code = ua.main(argv, runner=runner, root=tmp_path, out_dir=out)
    return code, runner, out


def _registry(out: Path) -> list[dict]:
    path = out / "applied.jsonl"
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def test_dry_run_prints_plan_and_executes_nothing(tmp_path, capsys):
    code, runner, out = _run(tmp_path, ["graphifyy"], [_item()])
    text = capsys.readouterr().out
    assert code == 0
    assert runner.calls == []
    assert "uv tool upgrade graphifyy" in text
    assert "dry-run" in text.lower()
    assert _registry(out) == []


def test_without_approve_never_executes_even_with_accept_flags(tmp_path):
    code, runner, _ = _run(
        tmp_path, ["graphifyy", "--accept-flags"], [_item(verdict="revisar")]
    )
    assert code == 0
    assert runner.calls == []


def test_detenida_is_refused(tmp_path, capsys):
    code, runner, out = _run(
        tmp_path, ["graphifyy", "--approve"], [_item(verdict="detenida")]
    )
    assert code == 1
    assert runner.calls == []
    assert "detenida" in capsys.readouterr().out
    assert _registry(out) == []


def test_revisar_needs_accept_flags(tmp_path):
    code, runner, _ = _run(
        tmp_path, ["graphifyy", "--approve"], [_item(verdict="revisar")]
    )
    assert code == 1
    assert runner.calls == []
    second = tmp_path / "b"
    second.mkdir()
    code, runner, out = _run(
        second,
        ["graphifyy", "--approve", "--accept-flags"],
        [_item(verdict="revisar")],
    )
    assert code == 0
    assert _registry(out)[0]["result"] == "aplicada"


def test_bypass_command_is_rejected(tmp_path, capsys):
    item = _item()
    item["proposal"]["update"] = "uv tool upgrade graphifyy --yes"
    code, runner, out = _run(tmp_path, ["graphifyy", "--approve"], [item])
    assert code == 1
    assert runner.calls == []
    assert "bypass" in capsys.readouterr().out.lower()
    assert _registry(out) == []


def test_success_records_applied(tmp_path):
    code, runner, out = _run(tmp_path, ["graphifyy", "--approve"], [_item()])
    assert code == 0
    assert ["uv", "tool", "upgrade", "graphifyy"] in runner.calls
    assert any("src.local_ci" in " ".join(c) for c in runner.calls)
    rec = _registry(out)
    assert len(rec) == 1
    assert rec[0]["id"] == "graphifyy"
    assert rec[0]["from"] == "1.0.0" and rec[0]["to"] == "1.1.0"
    assert rec[0]["result"] == "aplicada"
    assert rec[0]["started"] and rec[0]["finished"]
    backup = tmp_path / ".frankenbrain/backups/upstreams" / TODAY / "graphifyy"
    assert (backup / "uv-tool-list.txt").exists()


def test_verification_failure_runs_rollback_and_records_reverted(tmp_path):
    runner = FakeRunner(fail_ci=True)
    code, runner, out = _run(tmp_path, ["graphifyy", "--approve"], [_item()], runner)
    assert code == 1
    assert ["uv", "tool", "install", "--force", "graphifyy==1.0.0"] in runner.calls
    assert _registry(out)[0]["result"] == "revertida"


def test_wrong_version_after_update_fails_verification(tmp_path):
    runner = FakeRunner(new_version="1.0.0")
    code, runner, out = _run(tmp_path, ["graphifyy", "--approve"], [_item()], runner)
    assert code == 1
    assert _registry(out)[0]["result"] == "revertida"


def test_app_mechanism_is_refused_with_instruction(tmp_path, capsys):
    item = _item(piece_id="ollama")
    code, runner, out = _run(tmp_path, ["ollama", "--approve"], [item])
    text = capsys.readouterr().out
    assert code == 1
    assert runner.calls == []
    assert "paso del operador" in text
    assert _registry(out) == []


def test_unknown_id_is_usage_error(tmp_path):
    code, runner, _ = _run(tmp_path, ["nope", "--approve"], [_item()])
    assert code == 2
    assert runner.calls == []


def test_registry_is_append_only(tmp_path):
    out = _setup(tmp_path, [_item()])
    (out / "applied.jsonl").write_text('{"id": "old"}\n', encoding="utf-8")
    ua.main(["graphifyy", "--approve"], runner=FakeRunner(), root=tmp_path, out_dir=out)
    lines = _registry(out)
    assert lines[0] == {"id": "old"} and lines[1]["id"] == "graphifyy"


def test_tampered_proposal_command_is_rejected(tmp_path, capsys):
    item = _item()
    item["proposal"]["update"] = "python -c 'print(1)'"
    code, runner, out = _run(tmp_path, ["graphifyy", "--approve"], [item])
    assert code == 1
    assert runner.calls == []
    assert "alterada" in capsys.readouterr().out.lower()
    assert _registry(out) == []


def test_path_traversal_in_run_command_is_rejected(tmp_path):
    called = []

    def runner(argv, cwd):
        called.append(argv)
        return 0, "ok"

    for bad in (
        "mkdir -p ../../escape",
        "cp a.txt ../../escape.txt",
        "uv tool list > ../../escape.txt",
        "editar ../../requirements.txt a black==26.5.1 y pip list",
    ):
        code, msg = ua.run_command(bad, runner, tmp_path)
        assert code == 1, bad
        assert "fuera de la raiz" in msg.lower() or "absoluta" in msg.lower()
    assert called == []


def test_multiline_version_check_requires_matching_package():
    listing = "other-plugin 1.1.0\ngraphifyy 1.0.0\n"
    assert not ua._version_matches(listing, "graphifyy", "1.1.0")
    assert ua._version_matches(listing, "graphifyy", "1.0.0")


def test_rollback_unverified_version_marks_revertida_manual(tmp_path):
    class StickyRunner(FakeRunner):
        def __call__(self, argv, cwd):
            self.calls.append(list(argv))
            if argv[:3] == ["uv", "tool", "upgrade"]:
                self.version = "1.1.0"
                return 0, "upgraded"
            if argv[:4] == ["uv", "tool", "install", "--force"]:
                # Exits 0 but fails to actually restore 1.0.0
                return 0, "pretended rollback"
            if "--version" in argv:
                return 0, f"graphify {self.version}"
            if "src.local_ci" in " ".join(argv):
                return 1, "ci red"
            return 0, ""

    code, _, out = _run(tmp_path, ["graphifyy", "--approve"], [_item()], StickyRunner())
    assert code == 1
    assert _registry(out)[0]["result"] == "revertida-manual"


def test_rollback_uses_actual_prestate_version(tmp_path):
    class PrestateRunner(FakeRunner):
        def __init__(self):
            super().__init__(fail_ci=True)
            self.version = "0.9.5"

        def __call__(self, argv, cwd):
            self.calls.append(list(argv))
            if argv[:3] == ["uv", "tool", "upgrade"]:
                self.version = "1.1.0"
                return 0, "upgraded"
            if argv[:4] == ["uv", "tool", "install", "--force"]:
                if "graphifyy==0.9.5" in argv:
                    self.version = "0.9.5"
                return 0, "reinstalled"
            if "--version" in argv:
                return 0, f"graphify {self.version}"
            if "src.local_ci" in " ".join(argv):
                return 1, "ci red"
            return 0, ""

    code, runner, out = _run(
        tmp_path, ["graphifyy", "--approve"], [_item(cur="1.0.0")], PrestateRunner()
    )
    assert code == 1
    assert ["uv", "tool", "install", "--force", "graphifyy==0.9.5"] in runner.calls
    assert _registry(out)[0]["result"] == "revertida"


def test_secrets_are_redacted_from_output_and_registry(tmp_path, capsys):
    class LeakyRunner(FakeRunner):
        def __call__(self, argv, cwd):
            code, out = super().__call__(argv, cwd)
            if argv[:3] == ["uv", "tool", "upgrade"]:
                return (
                    0,
                    "fetched https://alice:supersecret@example.com/pkg ghp_1234567890abcdef",
                )
            return code, out

    code, _, out = _run(tmp_path, ["graphifyy", "--approve"], [_item()], LeakyRunner())
    stdout = capsys.readouterr().out
    assert code == 0
    assert "supersecret" not in stdout
    assert "ghp_1234567890abcdef" not in stdout
    rec = _registry(out)[0]
    assert "supersecret" not in rec["output"]
    assert "ghp_1234567890abcdef" not in rec["output"]


def test_run_command_catches_oserror_and_bad_syntax(tmp_path):
    code, msg = ua.run_command('uv tool "unterminated', lambda a, c: (0, ""), tmp_path)
    assert code == 1 and "ValueError" in msg
    code, msg = ua.run_command(
        "cp missing.txt dest.txt", lambda a, c: (0, ""), tmp_path
    )
    assert code == 1 and "FileNotFoundError" in msg


def test_refusal_blocks_injected_latest_and_python_dash_c(tmp_path: Path):
    """Finding 1 (round 2): manipulated latest with && python -c must be rejected."""
    malicious_latest = '1.0.0 && python -c "print(12345)"'
    item = _item("rea", "lista", cur="0.9.0", new=malicious_latest)
    out = _setup(tmp_path, [item])
    called = []
    rc = ua.main(
        ["rea", "--approve"],
        runner=lambda argv, cwd: (called.append(argv) or 0, ""),
        root=tmp_path,
        out_dir=out,
    )
    assert rc == 1
    assert called == []
    # Defense in depth: _run_step directly rejects python -c
    code, msg = ua._run_step('python -c "print(12345)"', lambda a, c: (0, ""), tmp_path)
    assert code == 1 and "no permitida" in msg


def test_version_matches_strict_boundaries_and_extract_item_version():
    """Findings 2 & 3 (round 2): strict version boundary and per-item pre-state extraction."""
    assert not ua._version_matches("1.2.3", "foo", "1.2")
    assert not ua._version_matches("0.1.2.3", "foo", "1.2.3")
    assert ua._version_matches("foo v1.2.3", "foo", "1.2.3")
    multi = "other-plugin 9.9.9\ntarget-pkg 2.4.1\n"
    assert ua._extract_item_version(multi, "target-pkg") == "2.4.1"


def test_redact_secrets_extended_patterns():
    """Finding 4 (round 2): npm_, github_pat_, Authorization: Basic, JSON token."""
    raw = (
        "Authorization: Basic dXNlcjpwYXNz "
        "npm_abcdefghijklmnop github_pat_1234567890abcdef "
        '{"token": "super-secret-value", "api_key": "k-999"}'
    )
    redacted = ua.redact_secrets(raw)
    for leaked in (
        "dXNlcjpwYXNz",
        "npm_abcdefghijklmnop",
        "github_pat_1234567890abcdef",
        "super-secret-value",
        "k-999",
    ):
        assert leaked not in redacted
