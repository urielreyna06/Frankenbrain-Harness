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
            return (
                (1, "ci red")
                if self.fail_ci
                else (
                    0,
                    "Local CI (fast)\nSummary: 11 PASS, 0 FAIL, 0 NO_COVERAGE, 0 SKIP",
                )
            )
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


# --- D046 escalon 4: --auto-low-risk -------------------------------------


def _patch_item(**kw):
    kw.setdefault("cur", "1.0.0")
    kw.setdefault("new", "1.0.1")
    return _item(**kw)


def _fake_dispatch(verdict="APPROVE", output=None, status="ok"):
    from types import SimpleNamespace

    calls = []

    def dispatch_fn(task, allowlist, run, policy, budget, log_path, timeout_s):
        calls.append(task)
        out = output
        if out is None and verdict is not None:
            out = json.dumps(
                {
                    "verdict": verdict,
                    "findings": [],
                    "evidence": "verified version 1.0.1; CI Summary: 11 PASS, 0 FAIL",
                }
            )
        return SimpleNamespace(
            status=status, output=out, reason="fake" if status != "ok" else ""
        )

    dispatch_fn.calls = calls
    return dispatch_fn


def _auto(tmp_path, items, runner=None, dispatch_fn=None, argv=None):
    from src import council, quota_status

    out = _setup(tmp_path, items)
    state = tmp_path / "state"
    runner = runner or FakeRunner(new_version="1.0.1")
    routes = {
        "claude": "claude:sonnet:high",
        "codex": "codex:gpt-6-sol:high",
        "agy": "agy:gemini-4-neon-high",
        "muse": "muse:muse-wonder-1.0:high",
    }
    order = ["claude", "codex", "agy", "muse"]
    orig_routes, orig_report = council.load_routes, quota_status.build_report
    council.load_routes = lambda *a, **k: routes
    quota_status.build_report = lambda *a, **k: {
        "agents": [{"agent": n, "status": "AVAILABLE"} for n in order],
        "recommended_order": list(order),
    }
    try:
        code = ua.main(
            argv or ["--auto-low-risk", "--author", "codex"],
            runner=runner,
            root=tmp_path,
            out_dir=out,
            state_dir=state,
            dispatch_fn=dispatch_fn or _fake_dispatch(),
        )
    finally:
        council.load_routes, quota_status.build_report = orig_routes, orig_report
    return code, runner, out, state


def test_classifier_low_risk_patch_bump():
    low, reason = ua.classify_low_risk(_patch_item(), TODAY)
    assert low, reason
    assert ua.is_low_risk(_patch_item(), TODAY)


def test_classifier_rejects_new_flags_and_accept_flags():
    flagged = _patch_item(
        verdict="revisar",
        flags=[{"flag": "hooks-or-permissions", "evidence": "hooks/"}],
    )
    low, reason = ua.classify_low_risk(flagged, TODAY)
    assert not low and "accept-flags" in reason
    flagged_lista = _patch_item(flags=[{"flag": "major", "evidence": "major 1 -> 2"}])
    low, reason = ua.classify_low_risk(flagged_lista, TODAY)
    assert not low and "flags" in reason


def test_classifier_rejects_minor_bump_non_allowlisted_and_bypass():
    low, reason = ua.classify_low_risk(_patch_item(new="1.1.0"), TODAY)
    assert not low and "patch" in reason
    evil = _patch_item()
    evil["proposal"]["update"] = "eviltool upgrade graphifyy"
    low, reason = ua.classify_low_risk(evil, TODAY)
    assert not low and "allowlisted" in reason
    bypass = _patch_item()
    bypass["proposal"]["update"] = "uv tool upgrade graphifyy --yes"
    low, reason = ua.classify_low_risk(bypass, TODAY)
    assert not low and "bypass" in reason


def test_auto_low_risk_applied_verify_ci_advisor_approve(tmp_path):
    code, runner, out, state = _auto(tmp_path, [_patch_item()])
    assert code == 0
    assert ["uv", "tool", "upgrade", "graphifyy"] in runner.calls
    assert any("src.local_ci" in " ".join(c) for c in runner.calls)
    records = [
        json.loads(x) for x in (state / "upstream-auto.jsonl").read_text().splitlines()
    ]
    assert records[-1]["results"][0]["status"] == "applied"
    assert records[-1]["results"][0]["advisor"] == "APPROVE"


def test_auto_ci_failure_rolls_back(tmp_path):
    runner = FakeRunner(new_version="1.0.1", fail_ci=True)
    code, runner, out, state = _auto(tmp_path, [_patch_item()], runner=runner)
    assert code == 1
    assert ["uv", "tool", "install", "--force", "graphifyy==1.0.0"] in runner.calls
    rec = json.loads((state / "upstream-auto.jsonl").read_text().splitlines()[-1])
    assert rec["results"][0]["status"] == "rolled-back"


def test_auto_verify_failure_rolls_back(tmp_path):
    runner = FakeRunner(new_version="1.0.0")
    code, runner, out, state = _auto(tmp_path, [_patch_item()], runner=runner)
    assert code == 1
    assert ["uv", "tool", "install", "--force", "graphifyy==1.0.0"] in runner.calls
    rec = json.loads((state / "upstream-auto.jsonl").read_text().splitlines()[-1])
    assert rec["results"][0]["status"] == "rolled-back"


def test_auto_advisor_changes_and_no_answer_roll_back(tmp_path):
    code, runner, out, state = _auto(
        tmp_path / "a" if False else tmp_path,
        [_patch_item()],
        dispatch_fn=_fake_dispatch("CHANGES"),
    )
    assert code == 1
    assert ["uv", "tool", "install", "--force", "graphifyy==1.0.0"] in runner.calls
    rec = json.loads((state / "upstream-auto.jsonl").read_text().splitlines()[-1])
    assert rec["results"][0]["status"] == "rolled-back"


def test_auto_advisor_no_answer_rolls_back(tmp_path):
    code, runner, out, state = _auto(
        tmp_path,
        [_patch_item()],
        dispatch_fn=_fake_dispatch(verdict=None, output="", status="failed"),
    )
    assert code == 1
    rec = json.loads((state / "upstream-auto.jsonl").read_text().splitlines()[-1])
    assert rec["results"][0]["status"] == "rolled-back"
    assert rec["results"][0]["advisor"] == "BLOCKED"


def test_auto_non_low_risk_reported_never_applied(tmp_path, capsys):
    item = _patch_item(
        new="1.1.0", verdict="revisar", flags=[{"flag": "major", "evidence": "x"}]
    )
    code, runner, out, state = _auto(tmp_path, [item])
    assert code == 0
    assert runner.calls == []
    assert "REPORTED" in capsys.readouterr().out
    rec = json.loads((state / "upstream-auto.jsonl").read_text().splitlines()[-1])
    assert rec["results"][0]["status"] == "reported"


def test_auto_dry_run_applies_nothing(tmp_path, capsys):
    out = _setup(tmp_path, [_patch_item(), _patch_item(new="2.0.0")])
    # second id duplicates graphifyy; replace with a distinct reported item
    state = tmp_path / "state"
    runner = FakeRunner(new_version="1.0.1")
    dispatch_fn = _fake_dispatch()
    code = ua.main(
        ["--auto-low-risk", "--dry-run", "--author", "codex"],
        runner=runner,
        root=tmp_path,
        out_dir=out,
        state_dir=state,
        dispatch_fn=dispatch_fn,
    )
    text = capsys.readouterr().out
    assert code == 0
    assert runner.calls == []
    assert dispatch_fn.calls == []
    assert "WOULD-APPLY" in text and "REPORTED" in text
    assert not (state / "upstream-auto.jsonl").exists()


def test_auto_report_and_jsonl_written(tmp_path):
    code, runner, out, state = _auto(tmp_path, [_patch_item()])
    assert code == 0
    reports = list((state / "reports").glob("upstream-auto-*.md"))
    assert reports and "graphifyy" in reports[0].read_text()
    assert "applied" in reports[0].read_text()
    lines = (state / "upstream-auto.jsonl").read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["results"][0]["id"] == "graphifyy"


def test_auto_never_uses_accept_flags(tmp_path):
    out = _setup(tmp_path, [_patch_item()])
    code = ua.main(
        ["--auto-low-risk", "--accept-flags", "--author", "codex"],
        runner=FakeRunner(new_version="1.0.1"),
        root=tmp_path,
        out_dir=out,
        state_dir=tmp_path / "state",
        dispatch_fn=_fake_dispatch(),
    )
    assert code == 1


def test_weekly_health_has_auto_step_after_prepare():
    script = (Path(__file__).resolve().parents[1] / "bin/fbk-scheduled.ps1").read_text()
    start = script.index("'weekly-health' {")
    end = script.index("'pc-health'", start)
    block = script[start:end]
    assert "'-m', 'src.upstream_apply', '--auto-low-risk'" in block
    assert block.index("src.upstream_prepare") < block.index("src.upstream_apply")


# --- D046 round 2 review fixes ------------------------------------------


def test_classifier_rejects_prose_rollback_no_executable():
    item = _patch_item(piece_id="everything-claude-code")
    assert item["proposal"]["mechanism"] == "claude-plugin"
    low, reason = ua.classify_low_risk(item, TODAY)
    assert not low
    assert "not-low-risk: no executable rollback" in reason


def test_classifier_rejects_nonstable_or_partial_versions():
    for cur, new in [
        ("1.2.3rc1", "1.2.4"),
        ("1.2.3", "1.2.4rc1"),
        ("1.2", "1.2.1"),
        ("1.2.3", "1.3.4"),
        ("1.2.3", "2.2.4"),
    ]:
        low, reason = ua.classify_low_risk(_patch_item(cur=cur, new=new), TODAY)
        assert not low, (cur, new, reason)
        assert "patch" in reason
    low, reason = ua.classify_low_risk(_patch_item(cur="1.2.3", new="1.2.10"), TODAY)
    assert low, reason


def test_auto_installed_version_mismatch_skips(tmp_path):
    class MismatchRunner(FakeRunner):
        def __init__(self):
            super().__init__(new_version="1.0.1")
            self.version = "0.9.5"

    code, runner, out, state = _auto(tmp_path, [_patch_item()], runner=MismatchRunner())
    assert ["uv", "tool", "upgrade", "graphifyy"] not in runner.calls
    rec = json.loads((state / "upstream-auto.jsonl").read_text().splitlines()[-1])
    assert rec["results"][0]["status"] == "skipped"


def test_auto_rollback_failed_stops_batch_loudly(tmp_path, capsys):
    class BatchRunner:
        def __init__(self):
            self.calls = []
            self.versions = {"graphifyy": "1.0.0", "specify-cli": "1.0.0"}

        def __call__(self, argv, cwd):
            self.calls.append(list(argv))
            joined = " ".join(argv)
            if argv[:2] == ["graphify", "--version"]:
                return 0, f"graphify {self.versions['graphifyy']}"
            if argv[:2] == ["specify", "version"]:
                return 0, f"specify {self.versions['specify-cli']}"
            if argv[:3] == ["uv", "tool", "upgrade"]:
                self.versions[argv[3]] = "1.0.1"
                return 0, "upgraded"
            if argv[:4] == ["uv", "tool", "install", "--force"]:
                return 0, "pretended rollback"
            if "src.local_ci" in joined:
                return 1, "ci red"
            return 0, ""

    runner = BatchRunner()
    items = [_patch_item(), _patch_item(piece_id="spec-kit")]
    code, runner, out, state = _auto(tmp_path, items, runner=runner)
    text = capsys.readouterr().out
    assert code != 0
    assert "ROLLBACK-FAILED" in text
    assert not any(
        c[:3] == ["uv", "tool", "upgrade"] and "specify-cli" in c for c in runner.calls
    )
    rec = json.loads((state / "upstream-auto.jsonl").read_text().splitlines()[-1])
    assert len(rec["results"]) == 1
    assert rec["results"][0]["status"] == "rollback-failed"


def test_auto_requires_author(tmp_path):
    out = _setup(tmp_path, [_patch_item()])
    runner = FakeRunner(new_version="1.0.1")
    code = ua.main(
        ["--auto-low-risk"],
        runner=runner,
        root=tmp_path,
        out_dir=out,
        state_dir=tmp_path / "state",
        dispatch_fn=_fake_dispatch(),
    )
    assert code != 0
    assert runner.calls == []


def _patch_advisor(tmp_path, monkeypatch, order):
    from src import council, quota_status

    routes = {
        "claude": "claude:sonnet:high",
        "codex": "codex:gpt-6-sol:high",
        "agy": "agy:gemini-4-neon-high",
        "muse": "muse:muse-wonder-1.0:high",
    }
    monkeypatch.setattr(council, "load_routes", lambda *a, **k: routes)
    monkeypatch.setattr(
        quota_status,
        "build_report",
        lambda *a, **k: {
            "agents": [{"agent": n, "status": "AVAILABLE"} for n in order],
            "recommended_order": list(order),
        },
    )
    return tmp_path / "state"


def test_advisor_excludes_author_provider(tmp_path, monkeypatch):
    state = _patch_advisor(tmp_path, monkeypatch, ["muse", "claude", "codex"])
    dispatch_fn = _fake_dispatch()
    result = ua._advisor_gate(
        _patch_item(),
        tmp_path,
        state,
        dispatch_fn=dispatch_fn,
        author="muse",
    )
    assert result["verdict"] == "APPROVE"
    assert result["provider"] == "claude"
    assert dispatch_fn.calls[0].agent == "claude"


def test_advisor_no_eligible_provider_blocks_without_dispatch(tmp_path, monkeypatch):
    state = _patch_advisor(tmp_path, monkeypatch, ["muse"])
    dispatch_fn = _fake_dispatch()
    result = ua._advisor_gate(
        _patch_item(),
        tmp_path,
        state,
        dispatch_fn=dispatch_fn,
        author="muse",
    )
    assert result["verdict"] == "BLOCKED"
    assert dispatch_fn.calls == []


def test_advisor_rejects_trivial_or_versionless_evidence(tmp_path, monkeypatch):
    state = _patch_advisor(tmp_path, monkeypatch, ["claude", "muse"])
    for evidence in ("x", "this is a long evidence without the version number"):
        dispatch_fn = _fake_dispatch(
            output=json.dumps(
                {"verdict": "APPROVE", "findings": [], "evidence": evidence}
            )
        )
        result = ua._advisor_gate(
            _patch_item(),
            tmp_path,
            state,
            dispatch_fn=dispatch_fn,
            author="muse",
        )
        assert result["verdict"] == "BLOCKED", evidence


def test_weekly_health_auto_step_passes_author_muse():
    script = (Path(__file__).resolve().parents[1] / "bin/fbk-scheduled.ps1").read_text()
    start = script.index("'weekly-health' {")
    end = script.index("'pc-health'", start)
    block = script[start:end]
    assert "'--author', 'muse'" in block or '"--author", "muse"' in block


# --- D046 round 3 review fixes ------------------------------------------


def test_auto_unknown_installed_version_skips_before_backup(tmp_path):
    """CRITICAL-1: exit 0 but 'version unknown' must skip before backup."""

    class UnknownRunner(FakeRunner):
        def __call__(self, argv, cwd):
            self.calls.append(list(argv))
            if "--version" in argv:
                return 0, "version unknown"
            return 0, ""

    runner = UnknownRunner(new_version="1.0.1")
    code, runner, out, state = _auto(tmp_path, [_patch_item()], runner=runner)
    assert ["uv", "tool", "upgrade", "graphifyy"] not in runner.calls
    assert ["uv", "tool", "list"] not in runner.calls
    rec = json.loads((state / "upstream-auto.jsonl").read_text().splitlines()[-1])
    assert rec["results"][0]["status"] == "skipped"
    assert "installed version unknown" in rec["results"][0]["output"]


def test_manual_unknown_installed_version_stops_before_update(tmp_path):
    class UnknownRunner(FakeRunner):
        def __call__(self, argv, cwd):
            self.calls.append(list(argv))
            if "--version" in argv:
                return 0, "version unknown"
            return 0, ""

    runner = UnknownRunner()
    code, runner, out = _run(tmp_path, ["graphifyy", "--approve"], [_item()], runner)
    assert code != 0
    assert ["uv", "tool", "upgrade", "graphifyy"] not in runner.calls
    assert _registry(out)[0]["result"] != "aplicada"


def test_version_matches_rejects_suffix_and_partial_tokens():
    """CRITICAL-2: 1.0.1 must not match inside 1.0.1rc1."""
    assert not ua._version_matches("graphify 1.0.1rc1", "graphifyy", "1.0.1")
    assert not ua._version_matches("graphify 1.0.1-rc1", "graphifyy", "1.0.1")
    assert ua._version_matches("graphify 1.0.1", "graphifyy", "1.0.1")
    strict = getattr(ua, "_version_matches_strict", None)
    assert strict is not None
    assert not strict("graphify 1.0.1rc1", "graphifyy", "1.0.1")
    assert strict("graphify 1.0.1", "graphifyy", "1.0.1")


def test_auto_verify_rejects_prefixed_version_and_rolls_back(tmp_path):
    runner = FakeRunner(new_version="1.0.1rc1")
    code, runner, out, state = _auto(tmp_path, [_patch_item()], runner=runner)
    assert code == 1
    assert ["uv", "tool", "install", "--force", "graphifyy==1.0.0"] in runner.calls
    rec = json.loads((state / "upstream-auto.jsonl").read_text().splitlines()[-1])
    assert rec["results"][0]["status"] == "rolled-back"


def test_auto_rollback_verify_rejects_suffix_version(tmp_path):
    class SuffixRollbackRunner(FakeRunner):
        def __call__(self, argv, cwd):
            self.calls.append(list(argv))
            joined = " ".join(argv)
            if argv[:3] == ["uv", "tool", "upgrade"]:
                self.version = "1.0.1"
                return 0, "upgraded"
            if argv[:4] == ["uv", "tool", "install", "--force"]:
                self.version = "1.0.0rc1"
                return 0, "reinstalled"
            if "--version" in argv:
                return 0, f"graphify {self.version}"
            if "src.local_ci" in joined:
                return 1, "ci red"
            return 0, ""

    code, runner, out, state = _auto(
        tmp_path, [_patch_item()], runner=SuffixRollbackRunner()
    )
    assert code == 1
    rec = json.loads((state / "upstream-auto.jsonl").read_text().splitlines()[-1])
    assert rec["results"][0]["status"] == "rollback-failed"


def test_advisor_prompt_has_evidence_and_approve_must_quote_ci(tmp_path):
    """HIGH: advisor sees plan/version/CI; APPROVE must quote version + CI."""
    dispatch_fn = _fake_dispatch(
        output=json.dumps(
            {
                "verdict": "APPROVE",
                "findings": [],
                "evidence": "verified version 1.0.1 thoroughly, no CI line quoted",
            }
        )
    )
    code, runner, out, state = _auto(tmp_path, [_patch_item()], dispatch_fn=dispatch_fn)
    assert dispatch_fn.calls, "advisor was not dispatched"
    prompt = dispatch_fn.calls[0].prompt
    assert "uv tool upgrade graphifyy" in prompt
    assert "graphify 1.0.0" in prompt
    assert "graphify 1.0.1" in prompt
    assert "11 PASS" in prompt
    assert code == 1
    rec = json.loads((state / "upstream-auto.jsonl").read_text().splitlines()[-1])
    assert rec["results"][0]["status"] == "rolled-back"


def test_advisor_approve_quoting_version_and_ci_applies(tmp_path):
    dispatch_fn = _fake_dispatch(
        output=json.dumps(
            {
                "verdict": "APPROVE",
                "findings": [],
                "evidence": "verified version 1.0.1; CI Summary: 11 PASS, 0 FAIL",
            }
        )
    )
    code, runner, out, state = _auto(tmp_path, [_patch_item()], dispatch_fn=dispatch_fn)
    assert code == 0
    rec = json.loads((state / "upstream-auto.jsonl").read_text().splitlines()[-1])
    assert rec["results"][0]["status"] == "applied"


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


def test_pin_with_sha_suffix_is_accepted_and_nothing_else(tmp_path, capsys):
    """``upstream_prepare`` writes ``7.0.2 (sha=...)``; it was always refused."""
    item = _item()
    item["pin"] = "1.0.0 (sha=22f0b463)"
    pin = parse_pin(item["pin"])
    item["proposal"] = proposal("graphifyy", pin, "1.1.0", "o/r", TODAY)
    assert ua._refusal(item, False, TODAY) is None
    for bad in ("1.0.0 (sha=22f0b463) x", "1.0.0 (sha=;calc)", "1.0.0 --force"):
        assert "campo pin" in ua._refusal({**item, "pin": bad}, False, TODAY)


def test_plugin_list_with_version_on_the_next_line():
    listing = (
        "Installed plugins:\n\n  > context-mode@context-mode\n    Version: 2.2.4\n"
        "    Scope: user\n\n  > superpowers@superpowers-marketplace\n"
        "    Version: 7.0.2\n    Status: enabled\n"
    )
    assert ua._extract_item_version(listing, "superpowers") == "7.0.2"
    assert ua._version_matches(listing, "context-mode", "2.2.4")
    assert not ua._version_matches(listing, "superpowers", "2.2.4")
    assert ua._extract_item_version(listing, "ecc") == ""


def test_plugin_list_never_returns_the_version_of_another_plugin():
    other = "  > elements@superpowers-marketplace\n    Version: 1.0.0\n"
    lab = "  > superpowers-lab@other\n    Version: 3.0.0\n"
    mine = "  > superpowers@superpowers-marketplace\n    Version: 7.0.2\n"
    assert ua._extract_item_version(other + lab + mine, "superpowers") == "7.0.2"
    for listing in (other, other + lab):
        assert ua._extract_item_version(listing, "superpowers") == ""
        assert not ua._version_matches(listing, "superpowers", "1.0.0")
    assert ua._extract_item_version(mine + mine, "superpowers") == ""
