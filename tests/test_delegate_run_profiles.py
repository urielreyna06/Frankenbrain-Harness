"""Tests for D049 R2/R3/R5: named profiles, read-only sandbox, scratch, -f, closed stdin."""

from __future__ import annotations

import json
import subprocess
from contextlib import ExitStack
from pathlib import Path

import pytest

from src import delegate_dispatch as dd
from src import delegate_run as runner


def _setup_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    brief = repo / "brief.md"
    brief.write_text("Review this change.", encoding="utf-8")
    src_file = repo / "app.py"
    src_file.write_text("print('ok')\n", encoding="utf-8")
    vault_dir = repo / "vault" / "00_System"
    vault_dir.mkdir(parents=True)
    vault_note = vault_dir / "secret.md"
    vault_note.write_text("# note\n", encoding="utf-8")

    cfg = tmp_path / "delegate.toml"
    cfg.write_text(
        "allowlist = " + json.dumps([str(repo.resolve())]) + "\nalt_routes = []\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(dd, "_config_path", lambda: cfg)

    captured: list[tuple[list[str], dict]] = []

    def fake_spawn(command: list[str], **kwargs):
        captured.append((list(command), dict(kwargs)))
        kind = command[0]
        if kind == "opencode":
            out = json.dumps({"type": "result", "result": "ok"}) + "\n"
        elif kind == "muse":
            out = (
                json.dumps(
                    {
                        "payload_type": "run.terminal.completed",
                        "payload": {"terminal": "completed", "text": "ok"},
                    }
                )
                + "\n"
            )
        else:
            out = "ok\n"
        return subprocess.CompletedProcess(command, 0, out, "")

    monkeypatch.setattr(dd, "spawn", fake_spawn)
    return repo, brief, src_file, vault_note, captured


def test_codex_critic_profile_defaults_to_read_only_and_blocks_escalation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    repo, brief, _, _, captured = _setup_repo(tmp_path, monkeypatch)
    code = runner.main(
        [
            "--item",
            "D049",
            "--stage",
            "review",
            "--profile",
            "codex-critic",
            "--brief",
            str(brief),
            "--repo",
            str(repo),
            "--budget",
            "5000",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["route"] == "codex:gpt-6-sol:medium"
    assert payload["sandbox"] == "read-only"
    assert len(captured) == 1
    argv, _ = captured[0]
    assert argv[:4] == ["codex", "exec", "--sandbox", "read-only"]
    assert "model_reasoning_effort=medium" in argv

    # Escalating a locked read-only profile to workspace-write must be blocked.
    captured.clear()
    code_esc = runner.main(
        [
            "--item",
            "D049",
            "--stage",
            "review",
            "--profile",
            "codex-critic",
            "--sandbox",
            "workspace-write",
            "--brief",
            str(brief),
            "--repo",
            str(repo),
            "--budget",
            "5000",
        ]
    )
    assert code_esc == dd.EXIT_CODES["blocked"]
    assert not captured
    assert "profile_read_only" in capsys.readouterr().out


def test_deepseek_plan_uses_scratch_agent_plan_and_attach_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    repo, brief, src_file, _, captured = _setup_repo(tmp_path, monkeypatch)
    code = runner.main(
        [
            "--item",
            "D049",
            "--stage",
            "plan",
            "--profile",
            "deepseek-plan",
            "--brief",
            str(brief),
            "--repo",
            str(repo),
            "--attach",
            "app.py",
            "--budget",
            "5000",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    scratch = Path(payload["cwd"])
    assert scratch.is_dir()
    assert scratch.is_relative_to(repo / ".frankenbrain" / "runs" / "D049")
    assert len(captured) == 1
    argv, kwargs = captured[0]
    assert argv[:4] == ["opencode", "run", "-m", "deepseek/deepseek-v3"]
    assert "--variant" not in argv
    assert "--agent" in argv and argv[argv.index("--agent") + 1] == "plan"
    assert "-f" in argv and argv[argv.index("-f") + 1] == str(src_file.resolve())
    assert argv.index("-f") < argv.index("--")
    assert Path(kwargs["cwd"]) == scratch


def test_muse_review_profile_native_and_opencode_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    repo, brief, _, _, captured = _setup_repo(tmp_path, monkeypatch)
    code = runner.main(
        [
            "--item",
            "D049",
            "--stage",
            "review",
            "--profile",
            "muse-review",
            "--brief",
            str(brief),
            "--repo",
            str(repo),
            "--budget",
            "5000",
        ]
    )
    assert code == 0
    capsys.readouterr()
    argv_native, _ = captured[0]
    assert argv_native[0] == "muse"
    assert "--agent" not in argv_native

    captured.clear()
    code_oc = runner.main(
        [
            "--item",
            "D049",
            "--stage",
            "review",
            "--profile",
            "muse-review",
            "--route",
            "opencode:muse/spark",
            "--brief",
            str(brief),
            "--repo",
            str(repo),
            "--budget",
            "5000",
        ]
    )
    assert code_oc == 0
    capsys.readouterr()
    argv_oc, _ = captured[0]
    assert argv_oc[0] == "opencode"
    assert "--agent" in argv_oc and argv_oc[argv_oc.index("--agent") + 1] == "muse"


def test_attach_rejects_vault_paths_and_non_opencode_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    repo, brief, _, vault_note, captured = _setup_repo(tmp_path, monkeypatch)
    code_vault = runner.main(
        [
            "--item",
            "D049",
            "--stage",
            "plan",
            "--profile",
            "deepseek-plan",
            "--brief",
            str(brief),
            "--repo",
            str(repo),
            "--attach",
            str(vault_note),
            "--budget",
            "5000",
        ]
    )
    assert code_vault == dd.EXIT_CODES["blocked"]
    assert not captured
    assert "attach_in_vault_forbidden" in capsys.readouterr().out

    code_codex = runner.main(
        [
            "--item",
            "D049",
            "--stage",
            "review",
            "--profile",
            "codex-critic",
            "--brief",
            str(brief),
            "--repo",
            str(repo),
            "--attach",
            "app.py",
            "--budget",
            "5000",
        ]
    )
    assert code_codex == dd.EXIT_CODES["blocked"]
    assert not captured
    assert "attach only supported for opencode routes" in capsys.readouterr().out


def test_pipe_options_closes_stdin_with_devnull_when_no_input():
    with ExitStack() as stack:
        opts = dd._pipe_options({}, None, True, stack)
        assert opts["stdin"] == subprocess.DEVNULL
    with ExitStack() as stack:
        opts_in = dd._pipe_options({}, b"hello", True, stack)
        assert opts_in["stdin"] != subprocess.DEVNULL


def test_build_command_rejects_invalid_sandbox_and_opencode_agent(tmp_path: Path):
    bad_sandbox = dd.DelegationTask(
        task_id="t",
        prompt="p",
        repo=str(tmp_path),
        cwd=str(tmp_path),
        agent="codex",
        route="codex:gpt-6-sol:medium",
        sandbox="danger-full-access",  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match="invalid sandbox"):
        dd.build_command(bad_sandbox, tmp_path)

    bad_agent = dd.DelegationTask(
        task_id="t",
        prompt="p",
        repo=str(tmp_path),
        cwd=str(tmp_path),
        agent="opencode",
        route="opencode:deepseek/deepseek-v3",
        opencode_agent="--bypass",
    )
    with pytest.raises(ValueError, match="invalid opencode_agent"):
        dd.build_command(bad_agent, tmp_path)

    bad_ro = dd.DelegationTask(
        task_id="t",
        prompt="p",
        repo=str(tmp_path),
        cwd=str(tmp_path),
        agent="claude",
        route="claude:sonnet",
        sandbox="read-only",
    )
    with pytest.raises(ValueError, match="read-only sandbox not supported"):
        dd.build_command(bad_ro, tmp_path)


def test_codex_critic_rejects_non_codex_route_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    repo, brief, _, _, captured = _setup_repo(tmp_path, monkeypatch)
    code = runner.main(
        [
            "--item",
            "D049",
            "--stage",
            "review",
            "--profile",
            "codex-critic",
            "--route",
            "claude:sonnet",
            "--brief",
            str(brief),
            "--repo",
            str(repo),
            "--budget",
            "5000",
        ]
    )
    assert code == dd.EXIT_CODES["blocked"]
    assert not captured
    assert "read-only sandbox not supported" in capsys.readouterr().out


def test_dispatch_blocks_incompatible_fallback_route_without_crash(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    src_file = repo / "app.py"
    src_file.write_text("x = 1\n", encoding="utf-8")

    def fake_429(command: list[str], **kwargs):
        return subprocess.CompletedProcess(command, 1, "", "429 rate limit")

    task = dd.DelegationTask(
        task_id="t-fb",
        prompt="plan",
        repo=str(repo),
        cwd=str(repo),
        agent="opencode",
        route="opencode:deepseek/deepseek-v3",
        opencode_agent="plan",
        attach=(str(src_file),),
    )
    res = dd.dispatch(
        task,
        allowlist=[str(repo)],
        run=fake_429,
        policy=dd.FallbackPolicy(max_attempts=3, alt_routes=("claude:sonnet",)),
        budget=dd.Budget(5000),
        log_path=tmp_path / "log.jsonl",
    )
    assert res.status == "blocked"
    assert "incompatible_fallback_route" in res.reason


def test_direct_dispatch_blocks_outside_repo_and_vault_attachments(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    vault_dir = repo / "vault" / "00_System"
    vault_dir.mkdir(parents=True)
    vault_note = vault_dir / "note.md"
    vault_note.write_text("# secret\n", encoding="utf-8")

    called: list[list[str]] = []

    def forbidden_run(command: list[str], **kwargs):
        called.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    for bad_path, expected in (
        (str(outside), "attach_outside_repo"),
        (str(vault_note), "attach_in_vault_forbidden"),
    ):
        task = dd.DelegationTask(
            task_id="t-direct",
            prompt="plan",
            repo=str(repo),
            cwd=str(repo),
            agent="opencode",
            route="opencode:deepseek/deepseek-v3",
            attach=(bad_path,),
        )
        with pytest.raises(ValueError, match=expected):
            dd.build_command(task, repo)
        res = dd.dispatch(
            task,
            allowlist=[str(repo)],
            run=forbidden_run,
            budget=dd.Budget(5000),
            log_path=tmp_path / "log.jsonl",
        )
        assert res.status == "blocked"
        assert expected in res.reason
        assert not called
