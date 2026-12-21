"""B21 fbk-delegate CLI: exit codes, fail-closed config, scrubbed logs."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.delegate_dispatch import main, spawn
from tests.fixtures_delegate import make_fake_run, make_repos

CORE = Path(__file__).resolve().parents[1]


def test_muse_cmd_uses_prompt_file_for_quoted_prompt(monkeypatch):
    prompt = 'Say "ok" & keep spaces'
    captured = {}

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["path"] = Path(argv[argv.index("--prompt-file") + 1])
        captured["prompt"] = captured["path"].read_text(encoding="utf-8")
        assert kwargs.get("shell") is not True
        return SimpleNamespace(
            returncode=0,
            stdin=None,
            stdout=None,
            stderr=None,
            communicate=lambda **kw: (b"ok", b""),
        )

    monkeypatch.setattr(
        "src.delegate_dispatch.shutil.which", lambda _: "C:/muse/muse.cmd"
    )
    monkeypatch.setattr("src.delegate_dispatch.subprocess.Popen", fake_popen)
    monkeypatch.setattr("src.delegate_dispatch._IS_WINDOWS", True)
    result = spawn(["muse", "exec", "--json", "--", prompt], text=True)
    assert result.stdout == "ok"
    assert captured["argv"][0] == "C:/muse/muse.cmd"
    assert captured["prompt"] == prompt
    assert prompt not in captured["argv"]
    assert "--prompt-file" in captured["argv"]
    assert not captured["path"].exists()


def _write_config(tmp_path, body=None) -> Path:
    path = tmp_path / "delegate.toml"
    repo = tmp_path.resolve() / "repo_a"
    path.write_text(
        body or f"allowlist = [{json.dumps(str(repo))}]\nalt_routes = []\n", "utf-8"
    )
    return path


@pytest.fixture(autouse=True)
def _trusted_config(tmp_path, monkeypatch):
    """Treat tmp_path as CORE and point FBK_DELEGATE_CONFIG at a valid config."""
    monkeypatch.setattr("src.delegate_dispatch.CORE", tmp_path.resolve())
    monkeypatch.setenv("FBK_DELEGATE_CONFIG", str(_write_config(tmp_path)))


def _argv(tmp_path, repo, **over):
    opts = {
        "--task-id": "t1",
        "--prompt": "do it",
        "--repo": str(repo),
        "--cwd": str(repo),
        "--route": "claude:haiku",
        "--budget": "100000",
        "--log": str(tmp_path / "log.jsonl"),
    }
    opts.update(over)
    return [x for kv in opts.items() if kv[1] is not None for x in kv]


def test_ok_exit_zero_and_summary_shape(tmp_path, capsys):
    repo, _, _ = make_repos(tmp_path)
    code = main(_argv(tmp_path, repo), run=make_fake_run("ok"))
    summary = json.loads(capsys.readouterr().out.strip())
    assert code == 0
    # D098: without --dest the delegate's text is returned as "output".
    assert set(summary) == {"status", "attempts", "reason", "route", "output"}
    assert summary["status"] == "ok" and summary["route"] == "claude:haiku"


@pytest.mark.parametrize(
    ("mode", "status", "code"),
    [("trust_denied", "failed", 4), ("nonzero", "failed", 4)],
)
def test_exit_code_per_failed_status(tmp_path, capsys, mode, status, code):
    repo, _, _ = make_repos(tmp_path)
    assert main(_argv(tmp_path, repo), run=make_fake_run(mode)) == code
    assert json.loads(capsys.readouterr().out)["status"] == status


def test_blocked_exit_three_for_out_of_scope_cwd(tmp_path, capsys):
    repo, _, external = make_repos(tmp_path)
    argv = _argv(tmp_path, repo, **{"--cwd": str(external)})
    fake = make_fake_run("ok")
    assert main(argv, run=fake) == 3
    assert fake.calls == 0
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"


def test_no_go_exit_five(tmp_path, capsys):
    repo, _, _ = make_repos(tmp_path)
    argv = _argv(tmp_path, repo, **{"--doc-type": "note"})
    assert main(argv, run=make_fake_run("ok")) == 5
    assert json.loads(capsys.readouterr().out)["status"] == "no_go"


def test_budget_exceeded_exit_six(tmp_path, capsys):
    repo, _, _ = make_repos(tmp_path)
    fake = make_fake_run("ok")
    assert main(_argv(tmp_path, repo, **{"--budget": "1"}), run=fake) == 6
    assert fake.calls == 0
    assert json.loads(capsys.readouterr().out)["status"] == "budget_exceeded"


def test_config_missing_fails_closed(tmp_path, capsys, monkeypatch):
    repo, _, _ = make_repos(tmp_path)
    monkeypatch.setenv("FBK_DELEGATE_CONFIG", str(tmp_path / "nope.toml"))
    argv = _argv(tmp_path, repo)
    fake = make_fake_run("ok")
    assert main(argv, run=fake) == 3
    summary = json.loads(capsys.readouterr().out)
    assert summary["status"] == "blocked" and summary["reason"] == "config_missing"
    assert fake.calls == 0


def test_cli_cannot_widen_allowlist(tmp_path, capsys):
    repo, _, external = make_repos(tmp_path)
    argv = _argv(
        tmp_path, repo, **{"--repo": str(external), "--cwd": str(external)}
    ) + ["--allowlist", str(external)]
    with pytest.raises(SystemExit) as exc:
        main(argv, run=make_fake_run("ok"))
    assert exc.value.code == 2
    argv = _argv(tmp_path, repo, **{"--repo": str(external), "--cwd": str(external)})
    assert main(argv, run=make_fake_run("ok")) == 3


def test_log_written_to_given_path(tmp_path):
    repo, _, _ = make_repos(tmp_path)
    log = tmp_path / "sub" / "d.jsonl"
    main(_argv(tmp_path, repo, **{"--log": str(log)}), run=make_fake_run("ok"))
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines and json.loads(lines[0])["task_id"] == "t1"


def test_secret_in_user_text_is_scrubbed_from_log(tmp_path):
    repo, _, _ = make_repos(tmp_path)
    secret = "sk-" + "A1b2C3d4" * 4
    log = tmp_path / "log.jsonl"
    over = {
        "--allow-direct-reason": f"use key {secret}",
        "--task-id": f"task {secret}",  # task_id is a logged field
    }
    main(_argv(tmp_path, repo, **over), run=make_fake_run("nonzero"))
    text = log.read_text(encoding="utf-8")
    assert "task [REDACTED]" in text
    assert secret not in text


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="bin/fbk-delegate is a POSIX bash script, not a Win32 executable; requires bash",
)
def test_bin_fbk_delegate_help():
    env = {**os.environ}
    env["FRANKENBRAIN_PYTHON"] = sys.executable
    done = subprocess.run(
        [str(CORE / "bin" / "fbk-delegate"), "--help"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert done.returncode == 0
    assert "--budget" in done.stdout


def _run_main(tmp_path, repo, capsys, run=None, **over):
    code = main(_argv(tmp_path, repo, **over), run=run or make_fake_run("ok"))
    return code, json.loads(capsys.readouterr().out)


def test_config_flag_removed(tmp_path):
    repo, _, _ = make_repos(tmp_path)
    with pytest.raises(SystemExit) as exc:
        main(_argv(tmp_path, repo) + ["--config", str(tmp_path / "x.toml")])
    assert exc.value.code == 2


def test_config_outside_core_is_untrusted(tmp_path, capsys, monkeypatch):
    repo, _, _ = make_repos(tmp_path)
    core = tmp_path / "core"
    core.mkdir()
    monkeypatch.setattr("src.delegate_dispatch.CORE", core.resolve())
    fake = make_fake_run("ok")
    code, out = _run_main(tmp_path, repo, capsys, fake)
    assert (code, out["reason"]) == (3, "config_untrusted") and fake.calls == 0


@pytest.mark.usefixtures("require_symlinks")
def test_config_symlink_escaping_core_is_untrusted(tmp_path, capsys, monkeypatch):
    repo, _, _ = make_repos(tmp_path)
    core = tmp_path / "core"
    core.mkdir()
    link = core / "delegate.toml"
    link.symlink_to(tmp_path / "delegate.toml")
    monkeypatch.setattr("src.delegate_dispatch.CORE", core.resolve())
    monkeypatch.setenv("FBK_DELEGATE_CONFIG", str(link))
    code, out = _run_main(tmp_path, repo, capsys)
    assert (code, out["reason"]) == (3, "config_untrusted")


@pytest.mark.parametrize(
    "body",
    [
        'allowlist = ["/"]\n',
        'allowlist = ["/mnt"]\n',
        'allowlist = ["relative/path"]\n',
        'allowlist = "/mnt/a/b"\n',
        "allowlist = [1]\n",
        'allowlist = ["/tmp/a/../b/c"]\n',
        'allowlist = ["/tmp/a/b"]\nalt_routes = ["bash:rm"]\n',
        'allowlist = ["/tmp/a/b"]\nalt_routes = "claude:x"\n',
    ],
)
def test_invalid_config_is_rejected(tmp_path, capsys, monkeypatch, body):
    repo, _, _ = make_repos(tmp_path)
    monkeypatch.setenv("FBK_DELEGATE_CONFIG", str(_write_config(tmp_path, body)))
    fake = make_fake_run("ok")
    code, out = _run_main(tmp_path, repo, capsys, fake)
    assert (code, out["reason"]) == (3, "config_invalid") and fake.calls == 0


def test_allowlist_ancestor_of_home_is_invalid(tmp_path, capsys, monkeypatch):
    repo, _, _ = make_repos(tmp_path)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: repo / "h" / "u"))
    body = f"allowlist = [{json.dumps(str(repo))}]\n"
    monkeypatch.setenv("FBK_DELEGATE_CONFIG", str(_write_config(tmp_path, body)))
    code, out = _run_main(tmp_path, repo, capsys)
    assert (code, out["reason"]) == (3, "config_invalid")


def test_cli_alt_route_cannot_widen_config(tmp_path, capsys):
    repo, _, _ = make_repos(tmp_path)
    fake = make_fake_run("429")
    over = {"--alt-route": "claude:opus"}
    code, out = _run_main(tmp_path, repo, capsys, fake, **over)
    assert (code, out["reason"]) == (3, "alt_route_not_authorized")
    assert fake.calls == 0


def test_cli_alt_route_selects_from_config(tmp_path, capsys, monkeypatch):
    repo, _, _ = make_repos(tmp_path)
    body = f'allowlist = [{json.dumps(str(repo))}]\nalt_routes = ["claude:sonnet"]\n'
    monkeypatch.setenv("FBK_DELEGATE_CONFIG", str(_write_config(tmp_path, body)))
    fake = make_fake_run("429")
    code, out = _run_main(
        tmp_path, repo, capsys, fake, **{"--alt-route": "claude:sonnet"}
    )
    assert fake.calls == 2 and out["status"] == "failed"


@pytest.mark.parametrize("value", ["0", "-1"])
def test_max_attempts_below_one_is_invalid_input(tmp_path, capsys, value):
    repo, _, _ = make_repos(tmp_path)
    fake = make_fake_run("ok")
    code, out = _run_main(tmp_path, repo, capsys, fake, **{"--max-attempts": value})
    assert code == 3 and out["reason"].startswith("invalid_input")
    assert fake.calls == 0


def test_spawn_error_is_logged_failed_exit_four(tmp_path, capsys):
    repo, _, _ = make_repos(tmp_path)

    def boom(command, **kw):
        raise FileNotFoundError("claude")

    code, out = _run_main(tmp_path, repo, capsys, boom)
    assert (code, out["status"], out["reason"]) == (4, "failed", "spawn_error")
    lines = (tmp_path / "log.jsonl").read_text().splitlines()
    assert json.loads(lines[-1])["reason"] == "spawn_error"


def test_unreadable_prompt_file_is_invalid_input(tmp_path, capsys):
    repo, _, _ = make_repos(tmp_path)
    over = {"--prompt": None, "--prompt-file": str(tmp_path / "missing.txt")}
    code, out = _run_main(tmp_path, repo, capsys, **over)
    assert code == 3 and out["reason"].startswith("invalid_input")


def test_log_write_error_is_reported_not_raised(tmp_path, capsys):
    repo, _, _ = make_repos(tmp_path)
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    over = {"--log": str(blocker / "sub" / "d.jsonl")}
    code, out = _run_main(tmp_path, repo, capsys, **over)
    assert code == 4 and out["reason"].startswith("io_error")


def test_malformed_toml_is_config_invalid(tmp_path, capsys, monkeypatch):
    repo, _, _ = make_repos(tmp_path)
    config = _write_config(tmp_path, 'allowlist = ["C:\\Users\\user"]\n')
    monkeypatch.setenv("FBK_DELEGATE_CONFIG", str(config))
    fake = make_fake_run("ok")

    code, summary = _run_main(tmp_path, repo, capsys, fake)

    assert (code, summary["reason"]) == (3, "config_invalid")
    assert fake.calls == 0


def _muse_terminal(terminal, text, reason=None):
    return json.dumps(
        {
            "schema_version": 1,
            "record_type": "event",
            "payload_type": f"run.terminal.{terminal}",
            "payload": {
                "kind": "run_terminal",
                "reason": reason,
                "terminal": terminal,
                "text": text,
            },
        }
    )


def test_extract_muse_text_new_schema_success():
    from src.delegate_dispatch import _extract_muse_text

    assert _extract_muse_text(_muse_terminal("completed", "ok")) == "ok"


def test_extract_muse_text_new_schema_failed_terminal():
    from src.delegate_dispatch import _extract_muse_text

    assert _extract_muse_text(_muse_terminal("failed", "boom")) is None
    assert _extract_muse_text(_muse_terminal("cancelled", "x")) is None
    assert _extract_muse_text(_muse_terminal("completed", "x", reason="err")) is None


def test_extract_muse_text_new_schema_mixed_records_uses_last():
    from src.delegate_dispatch import _extract_muse_text

    usage = json.dumps(
        {
            "record_type": "event",
            "payload_type": "run_usage",
            "payload": {"text": "ignored"},
        }
    )
    out = "\n".join(
        [
            usage,
            _muse_terminal("completed", "first"),
            usage,
            _muse_terminal("completed", "last"),
        ]
    )
    assert _extract_muse_text(out) == "last"


def test_extract_muse_text_old_schema_still_works():
    from src.delegate_dispatch import _extract_muse_text

    ok = json.dumps({"type": "result", "result": "hi", "is_error": False})
    bad = json.dumps({"type": "result", "result": "hi", "is_error": True})
    assert _extract_muse_text(ok) == "hi"
    assert _extract_muse_text(bad) is None
    assert _extract_muse_text("not json") is None


def test_extract_muse_text_empty_text_is_none():
    from src.delegate_dispatch import _extract_muse_text

    assert _extract_muse_text(_muse_terminal("completed", "  ")) is None
