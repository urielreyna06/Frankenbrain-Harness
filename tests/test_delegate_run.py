"""D049 P1: interfaz y rutas del runner, sin ejecutar proveedores."""

import json
from pathlib import Path

import pytest

from src import delegate_dispatch as dd
from src import delegate_run as runner


@pytest.fixture
def lane(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "brief.md").write_text("Revisa el diseño.\n", encoding="utf-8")
    config = tmp_path / "delegate.toml"
    config.write_text(
        "allowlist = " + json.dumps([str(repo.resolve())]) + "\nalt_routes = []\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(dd, "_config_path", lambda: config)
    calls = []

    def fake(task, **options):
        calls.append((task, options))
        options["dest"].write_text("Respuesta fake\n", encoding="utf-8")
        options["log_path"].write_text('{"fake": true}\n', encoding="utf-8")
        return dd.DispatchResult("ok", 1, (), "Respuesta fake\n", "ok")

    def forbidden_spawn(*args, **kwargs):
        pytest.fail("Ningún proveedor debe ejecutarse en estas pruebas")

    monkeypatch.setattr(dd, "dispatch", fake)
    monkeypatch.setattr(dd, "spawn", forbidden_spawn)
    monkeypatch.setattr(runner, "CORE", repo)
    return repo, config, calls


def arguments(**changes):
    values = {
        "item": "D049",
        "stage": "review",
        "profile": "critic",
        "brief": "brief.md",
        "route": "codex:placeholder:medium",
        "budget": "1000",
    }
    return [
        part
        for key, value in {**values, **changes}.items()
        for part in ("--" + key, str(value))
    ]


def test_cli_paths_log_and_structured_result(lane, capsys):
    repo, _, calls = lane
    assert runner.main(arguments()) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    task, options = calls[0]
    run_dir = repo / ".frankenbrain" / "runs" / "D049"
    assert options["dest"] == run_dir / "review-critic.md"
    assert options["dest"].read_text(encoding="utf-8") == "Respuesta fake\n"
    assert options["log_path"] == run_dir / "review-critic.jsonl"
    assert task.prompt == "Revisa el diseño.\n"
    assert (task.repo, task.cwd) == (str(repo.resolve()), str(repo.resolve()))
    assert task.task_id == "D049:review:critic"
    assert task.route == "codex:placeholder:medium"
    assert options["allowlist"] == [str(repo.resolve())]
    assert options["budget"].limit == 1000
    assert options["policy"].max_attempts == 2
    assert options["policy"].alt_routes == ()
    assert options["run"] is dd.spawn
    assert result["status"] == "ok" and result["attempts"] == 1
    assert result["reason"] == "ok" and result["item"] == "D049"
    assert result["stage"] == "review" and result["profile"] == "critic"
    assert result["route"] == task.route
    assert result["dest"] == str(options["dest"])
    assert result["log"] == str(options["log_path"])
    assert result["log_prefix"] == "[D049 · review · critic · placeholder]"
    assert result["log_prefix"] in captured.err
    assert (
        json.loads((run_dir / "review-critic.json").read_text(encoding="utf-8"))
        == result
    )
    assert len(calls) == 1


def test_cli_explicit_repo_does_not_depend_on_cwd(lane, monkeypatch, tmp_path):
    repo, _, calls = lane
    monkeypatch.chdir(tmp_path)
    assert runner.main(arguments(repo=repo, brief=repo / "brief.md")) == 0
    assert calls[0][0].repo == str(repo.resolve())


@pytest.mark.parametrize("field", ["item", "stage", "profile"])
@pytest.mark.parametrize(
    "value",
    [
        "",
        "..",
        "../escape",
        "a/b",
        "a\\b",
        "a:b",
        "a b",
        "-flag",
        "á",
        "x\n",
        "CON",
        "LPT1",
        "x" * 65,
    ],
)
def test_cli_rejects_invalid_ids_without_dispatch(lane, capsys, field, value):
    repo, _, calls = lane
    with pytest.raises(SystemExit) as error:
        runner.main(arguments(**{field: value}))
    assert error.value.code == 2
    assert not calls and not (repo / ".frankenbrain").exists()
    assert "error" in capsys.readouterr().err


@pytest.mark.parametrize("field", ["budget", "max-attempts", "timeout"])
@pytest.mark.parametrize("value", ["0", "-1", "nan"])
def test_cli_rejects_invalid_limits_without_dispatch(lane, field, value):
    repo, _, calls = lane
    with pytest.raises(SystemExit) as error:
        runner.main(arguments(**{field: value}))
    assert error.value.code == 2
    assert not calls and not (repo / ".frankenbrain").exists()


@pytest.mark.parametrize(
    "field", ["item", "stage", "profile", "brief", "route", "budget"]
)
def test_cli_requires_inputs(lane, field):
    args = arguments()
    index = args.index("--" + field)
    with pytest.raises(SystemExit) as error:
        runner.main(args[:index] + args[index + 2 :])
    assert error.value.code == 2 and not lane[2]


@pytest.mark.parametrize(
    "route", ["bash:rm", "codex:-flag", "codex:", "codex:m\n", "codex:m:bogus"]
)
def test_cli_rejects_invalid_route_without_dispatch(lane, capsys, route):
    repo, _, calls = lane
    assert runner.main(arguments(route=route)) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"
    assert not calls and not (repo / ".frankenbrain").exists()


@pytest.mark.parametrize(
    "kind",
    ["missing", "directory", "empty", "encoding", "escape", "absolute", "dotdot"],
)
def test_paths_reject_invalid_brief_without_dispatch(lane, tmp_path, capsys, kind):
    repo, _, calls = lane
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    brief = repo / "brief.md"
    if kind == "missing":
        brief = repo / "missing.md"
    elif kind == "directory":
        brief = repo
    elif kind == "empty":
        brief.write_text(" \n", encoding="utf-8")
    elif kind == "encoding":
        brief.write_bytes(b"\xff")
    elif kind == "escape":
        brief = "../outside.md"
    elif kind == "absolute":
        brief = outside
    elif kind == "dotdot":
        brief = "sub/../brief.md"
    assert runner.main(arguments(brief=brief)) == 3
    assert json.loads(capsys.readouterr().out)["reason"].startswith("invalid_input:")
    assert not calls and not (repo / ".frankenbrain").exists()
    assert outside.read_text(encoding="utf-8") == "outside"


@pytest.mark.parametrize(
    "component",
    [
        ".frankenbrain",
        "runs",
        "D049",
        "review-critic.md",
        "review-critic.jsonl",
        "review-critic.json",
        "brief.md",
    ],
)
@pytest.mark.usefixtures("require_symlinks")
def test_paths_reject_symlink_escape(lane, tmp_path, component):
    repo, _, calls = lane
    outside = tmp_path / "outside"
    outside.mkdir()
    if component == "brief.md":
        target = outside / "brief.md"
        target.write_text("outside", encoding="utf-8")
        link = repo / component
        link.unlink()
        link.symlink_to(target)
    elif component in {"review-critic.md", "review-critic.jsonl", "review-critic.json"}:
        parent = repo / ".frankenbrain" / "runs" / "D049"
        parent.mkdir(parents=True)
        (parent / component).symlink_to(outside / component)
    else:
        parts = [".frankenbrain", "runs", "D049"]
        link = repo.joinpath(*parts[: parts.index(component) + 1])
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(outside, target_is_directory=True)
    before = list(outside.iterdir())
    assert runner.main(arguments()) == 3
    assert not calls and list(outside.iterdir()) == before


@pytest.mark.parametrize("kind", ["missing", "invalid", "untrusted", "unauthorized"])
def test_cli_config_fails_closed_before_creating_runs(lane, monkeypatch, capsys, kind):
    repo, config, calls = lane
    if kind == "missing":
        config.unlink()
    elif kind == "invalid":
        config.write_text("not toml", encoding="utf-8")
    elif kind == "untrusted":
        monkeypatch.setattr(dd, "_config_path", lambda: None)
    else:
        other = repo.parent / "other"
        other.mkdir()
        config.write_text(
            "allowlist = " + json.dumps([str(other.resolve())]), encoding="utf-8"
        )
    assert runner.main(arguments()) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"
    assert not calls and not (repo / ".frankenbrain").exists()


def test_cli_forwards_existing_limits_and_configured_fallback(lane):
    _, config, calls = lane
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "alt_routes = []", 'alt_routes = ["claude:placeholder"]'
        ),
        encoding="utf-8",
    )
    assert runner.main(arguments(**{"max-attempts": 1, "timeout": 17})) == 0
    options = calls[0][1]
    assert options["policy"].max_attempts == 1
    assert options["policy"].alt_routes == ("claude:placeholder",)
    assert options["timeout_s"] == 17


@pytest.mark.parametrize("status", ["blocked", "failed", "no_go", "budget_exceeded"])
def test_cli_preserves_dispatch_status_and_exit_code(lane, monkeypatch, capsys, status):
    repo, _, _ = lane
    monkeypatch.setattr(
        dd,
        "dispatch",
        lambda *a, **kw: dd.DispatchResult(status, 1, (), None, "fake_reason"),
    )
    assert runner.main(arguments()) == dd.EXIT_CODES[status]
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == status and result["reason"] == "fake_reason"
    assert result["attempts"] == 1
    assert not Path(result["dest"]).exists()
    assert (repo / ".frankenbrain/runs/D049/review-critic.json").is_file()


@pytest.mark.parametrize(
    "error,code", [(ValueError("invalid"), 3), (OSError("disk"), 4)]
)
def test_cli_dispatch_exceptions_are_structured(lane, monkeypatch, capsys, error, code):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(dd, "dispatch", fail)
    assert runner.main(arguments()) == code
    assert json.loads(capsys.readouterr().out)["attempts"] == 0


@pytest.mark.parametrize("suffix", [".md", ".jsonl", ".json"])
def test_paths_refuse_directories_in_artifact_slots(lane, suffix):
    repo, _, calls = lane
    (repo / ".frankenbrain/runs/D049" / ("review-critic" + suffix)).mkdir(parents=True)
    assert runner.main(arguments()) == 3
    assert not calls


def test_paths_reject_alternate_data_stream_without_dispatch(lane):
    repo, _, calls = lane
    assert runner.main(arguments(brief="brief.md:stream")) == 3
    assert not calls and not (repo / ".frankenbrain").exists()


def test_cli_missing_repo_is_blocked(lane, capsys):
    repo, _, calls = lane
    assert runner.main(arguments(repo=repo / "missing")) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"
    assert not calls


def test_cli_result_write_error_is_reported(lane, monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise OSError("disk")

    monkeypatch.setattr(dd, "_write_text_atomic", fail)
    assert runner.main(arguments()) == 4
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "failed"
    assert result["reason"] == "result_write_error: OSError"
    assert result["attempts"] == 1


def test_cli_orca_instruction_is_optional_and_visible_once(lane, capsys):
    assert runner.main(arguments()) == 0
    assert "Orca:" not in capsys.readouterr().err
    assert runner.main([*arguments(), "--orca-terminal"]) == 0
    captured = capsys.readouterr()
    assert captured.err.count("Orca:") == 1
    assert json.loads(captured.out)["log"] in captured.err


def test_cli_help_exposes_stage_and_profile_without_dispatch(lane, capsys):
    with pytest.raises(SystemExit) as error:
        runner.main(["--help"])
    assert error.value.code == 0
    help_text = capsys.readouterr().out
    assert all(
        flag in help_text for flag in ("--item", "--stage", "--profile", "--brief")
    )
    assert not lane[2]


def test_paths_tests_do_not_create_repository_runs(lane):
    checkout = Path(__file__).resolve().parents[1]
    assert not (checkout / "runs").exists()
    assert not (checkout / ".frankenbrain" / "runs").exists()
    assert runner.main(arguments()) == 0
    assert not (checkout / "runs").exists()
    assert not (checkout / ".frankenbrain" / "runs").exists()


# --- D049 P4: lock OpenCode entre procesos y kill del árbol (012-R06/F2.2) ---

import os  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402

from src.delegate_budget import Budget  # noqa: E402
from src.delegate_fallback import FallbackPolicy  # noqa: E402

CHECKOUT = Path(__file__).resolve().parents[1]


def _dispatch(tmp_path, run, route="opencode:m", **kw):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    task = dd.DelegationTask(
        task_id="t-lock",
        prompt="do it",
        repo=str(repo),
        cwd=str(repo),
        agent=route.partition(":")[0],
        route=route,
    )
    result = dd.dispatch(
        task,
        allowlist=[str(repo)],
        run=run,
        policy=kw.pop("policy", FallbackPolicy()),
        budget=Budget(limit=10_000),
        log_path=tmp_path / "log.jsonl",
        **kw,
    )
    return result, repo


def _ok_run(command, **kwargs):
    return subprocess.CompletedProcess(command, 0, '{"result":"ok"}', "")


def test_lock_second_process_waits_and_never_overlaps(tmp_path):
    lock_path = tmp_path / "opencode.lock"
    holder_script = tmp_path / "holder.py"
    holder_script.write_text(
        "import sys, time\n"
        f"sys.path.insert(0, {str(CHECKOUT)!r})\n"
        "from pathlib import Path\n"
        "from src.delegate_dispatch import opencode_lock\n"
        "with opencode_lock(Path(sys.argv[1]), timeout=5):\n"
        "    Path(sys.argv[2]).write_text('held', encoding='utf-8')\n"
        "    time.sleep(1.2)\n",
        encoding="utf-8",
    )
    held = tmp_path / "held.txt"
    holder = subprocess.Popen(
        [sys.executable, str(holder_script), str(lock_path), str(held)]
    )
    try:
        deadline = time.monotonic() + 10
        while not held.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert held.exists(), "el proceso titular nunca adquirió el lock"
        started = time.monotonic()
        with pytest.raises(dd.OpenCodeLockTimeout):
            with dd.opencode_lock(lock_path, timeout=0.2):
                pytest.fail("dos procesos dentro del lock a la vez")
        assert time.monotonic() - started < 5
        # Con espera suficiente, el segundo entra solo tras liberarse.
        with dd.opencode_lock(lock_path, timeout=10):
            pass
        assert holder.wait(timeout=10) == 0
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=10)


def test_lock_timeout_in_dispatch_is_clear_and_launches_nothing(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    lock_path = repo / ".frankenbrain" / "opencode.lock"
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return _ok_run(command)

    with dd.opencode_lock(lock_path, timeout=5):
        result, _ = _dispatch(tmp_path, run, opencode_lock_timeout_s=0.2)
    assert result.status == "failed"
    assert result.reason == "opencode_lock_timeout"
    assert calls == []
    records = [
        json.loads(line)
        for line in (tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert records[-1]["reason"] == "opencode_lock_timeout"


def test_lock_released_after_spawn_error(tmp_path):
    def boom(command, **kwargs):
        raise FileNotFoundError("opencode")

    result, repo = _dispatch(tmp_path, boom)
    assert (result.status, result.reason) == ("failed", "spawn_error")
    assert (repo / ".frankenbrain" / "opencode.lock").is_file()
    with dd.opencode_lock(repo / ".frankenbrain" / "opencode.lock", timeout=0.5):
        pass


def test_lock_released_after_timeout(tmp_path):
    def slow(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout") or 0)

    result, repo = _dispatch(tmp_path, slow, policy=FallbackPolicy(max_attempts=1))
    assert result.status == "failed"
    assert result.records[-1].exit_status == "timeout"
    with dd.opencode_lock(repo / ".frankenbrain" / "opencode.lock", timeout=0.5):
        pass


def test_non_opencode_route_does_not_take_opencode_lock(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    lock_path = repo / ".frankenbrain" / "opencode.lock"
    with dd.opencode_lock(lock_path, timeout=5):
        result, _ = _dispatch(
            tmp_path, _ok_run, route="claude:haiku", opencode_lock_timeout_s=0.2
        )
    assert result.status == "ok"


class FakeProcess:
    def __init__(self, *, timeout=False, wait_timeout=False, code=0):
        import io

        self.pid = 1234
        self.returncode = code
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO()
        self.stderr = io.BytesIO()
        self.timeout = timeout
        self.wait_timeout = wait_timeout
        self.calls = []

    def __enter__(self):
        pytest.fail("Popen context manager can wait without a timeout")

    def communicate(self, input=None, *, timeout):
        assert timeout is not None
        self.calls.append(("communicate", timeout, input))
        if self.timeout:
            raise subprocess.TimeoutExpired("fake", timeout)
        return b"hola\r\n", b""

    def wait(self, *, timeout):
        assert timeout is not None
        self.calls.append(("wait", timeout))
        if self.wait_timeout:
            raise subprocess.TimeoutExpired("fake", timeout)
        return self.returncode

    def kill(self):
        self.calls.append(("kill",))


def test_lock_released_after_success(tmp_path):
    result, repo = _dispatch(tmp_path, _ok_run)
    assert result.status == "ok"
    with dd.opencode_lock(repo / ".frankenbrain" / "opencode.lock", timeout=0):
        pass


def test_lock_recovers_after_owner_dies(tmp_path):
    lock_path = tmp_path / "opencode.lock"
    script = (
        "import os, sys; from pathlib import Path; "
        f"sys.path.insert(0, {str(CHECKOUT)!r}); "
        "from src.delegate_dispatch import opencode_lock\n"
        "with opencode_lock(Path(sys.argv[1]), timeout=1):\n"
        "    os._exit(0)\n"
    )
    holder = subprocess.Popen([sys.executable, "-c", script, str(lock_path)])
    try:
        assert holder.wait(timeout=2) == 0
        assert lock_path.is_file()
        with dd.opencode_lock(lock_path, timeout=0):
            pass
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=2)


def test_spawn_success_still_returns_completed_process(monkeypatch):
    process = FakeProcess()
    seen = []

    def popen(command, **kwargs):
        seen.append(kwargs)
        kwargs["stdout"].write(b"hola\r\n")
        return process

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(dd, "resolve_launcher", lambda cmd, **kw: cmd)
    done = dd.spawn(["fake"], timeout=1, capture_output=True, text=True)
    assert (done.returncode, done.stdout, done.stderr) == (0, "hola\n", "")
    assert process.stdout.closed and process.stderr.closed and process.stdin.closed
    assert seen[0]["bufsize"] == 0


@pytest.mark.parametrize("cleanup", ["verified", "unverifiable", "failed"])
def test_spawn_timeout_closes_pipes_and_maps_cleanup(monkeypatch, tmp_path, cleanup):
    process = FakeProcess(timeout=True, wait_timeout=cleanup != "verified")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: process)
    monkeypatch.setattr(dd, "resolve_launcher", lambda cmd, **kw: cmd)
    monkeypatch.setattr(dd, "_kill_process_tree", lambda proc: cleanup)
    result, repo = _dispatch(tmp_path, dd.spawn, policy=FallbackPolicy(max_attempts=1))
    assert result.status == "failed"
    if cleanup == "verified":
        assert result.records[-1].exit_status == "timeout"
        assert result.reason.startswith("timeout/")
    else:
        assert result.reason == "cleanup_" + cleanup
        assert result.records[-1].reason == result.reason
        assert len(result.records) == 1
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    assert len([call for call in process.calls if call[0] == "communicate"]) == 1
    assert any(call[0] == "wait" for call in process.calls)
    with dd.opencode_lock(repo / ".frankenbrain" / "opencode.lock", timeout=0):
        pass


@pytest.mark.parametrize("leader_exited", [False, True])
def test_windows_taskkill_success_never_proves_tree_dead(monkeypatch, leader_exited):
    process = FakeProcess(code=0 if leader_exited else None)
    killer = FakeProcess()
    seen = []

    def popen(command, **kwargs):
        seen.append((command, kwargs))
        return killer

    monkeypatch.setattr(dd, "_IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "Popen", popen)
    assert dd._kill_process_tree(process) == "unverifiable"
    assert seen[0][0] == ["taskkill", "/T", "/F", "/PID", "1234"]
    assert killer.calls[0][0] == "wait"


@pytest.mark.parametrize("mode", ["missing", "nonzero", "timeout"])
def test_windows_taskkill_failure_is_explicit(monkeypatch, mode):
    process = FakeProcess()
    killer = FakeProcess(wait_timeout=mode == "timeout", code=1)

    def popen(*args, **kwargs):
        if mode == "missing":
            raise FileNotFoundError("taskkill")
        return killer

    monkeypatch.setattr(dd, "_IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "Popen", popen)
    assert dd._kill_process_tree(process) == "failed"
    assert ("kill",) in process.calls
    if mode == "timeout":
        assert ("kill",) in killer.calls
        assert killer.stdin.closed and killer.stdout.closed and killer.stderr.closed


def test_spawn_exception_cleans_up_and_releases_lock(monkeypatch, tmp_path):
    process = FakeProcess()

    def boom(**kwargs):
        raise OSError("read failed")

    process.communicate = boom
    killed = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: process)
    monkeypatch.setattr(dd, "resolve_launcher", lambda cmd, **kw: cmd)
    monkeypatch.setattr(dd, "_kill_process_tree", lambda proc: killed.append(proc))
    result, repo = _dispatch(tmp_path, dd.spawn)
    assert (result.status, result.reason) == ("failed", "spawn_error")
    assert killed == [process]
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    with dd.opencode_lock(repo / ".frankenbrain" / "opencode.lock", timeout=0):
        pass


@pytest.mark.skipif(os.name != "nt", reason="shim .cmd solo en Windows")
def test_spawn_cmd_shim_reads_stdin_with_new_process_group(tmp_path, monkeypatch):
    shim = tmp_path / "echo-shim.cmd"
    shim.write_text("@echo off\r\nset /p LINE=\r\necho %LINE%\r\n", encoding="utf-8")
    real_popen = subprocess.Popen
    seen = []

    def spy_popen(command, **kwargs):
        seen.append(kwargs)
        return real_popen(command, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", spy_popen)
    done = dd.spawn(
        [str(shim)], input="hola stdin\n", timeout=2, capture_output=True, text=True
    )
    assert done.returncode == 0
    assert "hola stdin" in done.stdout
    expected_flag = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
    assert seen and seen[0].get("creationflags", 0) & expected_flag


@pytest.mark.parametrize("mode", ["success", "nonzero", "missing", "timeout"])
def test_windows_cleanup_outcome_reaches_dispatch(monkeypatch, tmp_path, mode):
    # An exited leader and a grandchild holding the output pipes must not
    # trigger a second communicate or an implicit context-manager wait.
    process = FakeProcess(timeout=True, code=0)
    killer = FakeProcess(
        code=0 if mode == "success" else 1, wait_timeout=mode == "timeout"
    )

    def popen(command, **kwargs):
        if command[0] == "taskkill":
            if mode == "missing":
                raise FileNotFoundError("taskkill")
            return killer
        return process

    monkeypatch.setattr(dd, "_IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(dd, "resolve_launcher", lambda cmd, **kw: cmd)
    result, repo = _dispatch(tmp_path, dd.spawn)
    reason = "cleanup_unverifiable" if mode == "success" else "cleanup_failed"
    assert (result.status, result.reason, result.attempts) == ("failed", reason, 1)
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    assert [call[0] for call in process.calls].count("communicate") == 1
    with dd.opencode_lock(repo / ".frankenbrain" / "opencode.lock", timeout=0):
        pass


def test_verified_kill_with_reap_timeout_is_unverifiable(monkeypatch):
    process = FakeProcess(timeout=True, wait_timeout=True)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: process)
    monkeypatch.setattr(dd, "resolve_launcher", lambda cmd, **kw: cmd)
    monkeypatch.setattr(dd, "_kill_process_tree", lambda proc: "verified")
    with pytest.raises(dd.ProcessTreeKillError, match="cleanup_unverifiable"):
        dd.spawn(["fake"], timeout=1, capture_output=True)
    assert process.stdout.closed and process.stderr.closed and process.stdin.closed


@pytest.mark.parametrize(
    "mode,expected",
    [("killed", "verified"), ("gone", "verified"), ("denied", "failed")],
)
def test_posix_cleanup_uses_original_group_after_leader_exit(
    monkeypatch, mode, expected
):
    process = FakeProcess(code=0)
    seen = []

    def killpg(pid, sig):
        seen.append((pid, sig))
        if mode == "gone":
            raise ProcessLookupError()
        if mode == "denied":
            raise PermissionError()

    monkeypatch.setattr(dd, "_IS_WINDOWS", False)
    monkeypatch.setattr(os, "killpg", killpg, raising=False)
    monkeypatch.setattr(dd.signal, "SIGKILL", 9, raising=False)
    assert dd._kill_process_tree(process) == expected
    assert seen == [(process.pid, dd.signal.SIGKILL)]


@pytest.mark.parametrize("failure", ["kill", "wait", "close"])
def test_cleanup_errors_are_failed_and_all_pipes_are_closed(monkeypatch, failure):
    process = FakeProcess(timeout=True)

    def denied(*args, **kwargs):
        raise OSError("access denied")

    def kill(proc):
        if failure == "kill":
            denied()
        return "verified"

    if failure == "wait":
        process.wait = denied
    if failure == "close":
        process.stdin.close = denied
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: process)
    monkeypatch.setattr(dd, "resolve_launcher", lambda cmd, **kw: cmd)
    monkeypatch.setattr(dd, "_kill_process_tree", kill)
    with pytest.raises(dd.ProcessTreeKillError, match="cleanup_failed"):
        dd.spawn(["fake"], timeout=1, capture_output=True)
    assert process.stdout.closed and process.stderr.closed


def test_spawn_cancellation_releases_lock_and_closes_pipes(monkeypatch, tmp_path):
    process = FakeProcess()

    def interrupt(**kwargs):
        raise KeyboardInterrupt()

    process.communicate = interrupt
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: process)
    monkeypatch.setattr(dd, "resolve_launcher", lambda cmd, **kw: cmd)
    monkeypatch.setattr(dd, "_kill_process_tree", lambda proc: "unverifiable")
    with pytest.raises(KeyboardInterrupt):
        _dispatch(tmp_path, dd.spawn)
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    with dd.opencode_lock(
        tmp_path / "repo" / ".frankenbrain" / "opencode.lock", timeout=0
    ):
        pass


def test_taskkill_interrupt_kills_both_processes(monkeypatch):
    process = FakeProcess()
    killer = FakeProcess()

    def interrupt(**kwargs):
        raise KeyboardInterrupt()

    killer.wait = interrupt
    monkeypatch.setattr(dd, "_IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: killer)
    with pytest.raises(KeyboardInterrupt):
        dd._kill_process_tree(process)
    assert ("kill",) in killer.calls
    assert ("kill",) in process.calls


def test_fallback_cleanup_waits_and_closes_once(monkeypatch):
    process = FakeProcess(wait_timeout=True)
    monkeypatch.setattr(dd, "_IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: FakeProcess(code=1))
    closed = []
    monkeypatch.setattr(
        dd, "_close_parent_pipes", lambda proc: closed.append(proc) or True
    )
    assert dd._cleanup_process(process) == "failed"
    assert [c[0] for c in process.calls] == ["kill", "wait"]
    assert closed == [process]


def test_happy_path_close_error_is_not_timeout(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: FakeProcess())
    monkeypatch.setattr(dd, "resolve_launcher", lambda cmd, **kw: cmd)
    monkeypatch.setattr(dd, "_close_parent_pipes", lambda proc: False)
    result, _ = _dispatch(tmp_path, dd.spawn)
    assert result.status == "failed"
    assert result.reason == "spawn_error"
    assert result.records[-1].exit_status != "timeout"


def test_real_timeout_with_inherited_output_and_unread_stdin(tmp_path):
    child = (
        "import subprocess,sys,time; "
        "subprocess.Popen([sys.executable,'-c','import time; time.sleep(5)'], "
        "close_fds=False); time.sleep(5)"
    )

    def run(command, **kwargs):
        return dd.spawn([sys.executable, "-c", child], **kwargs)

    started = time.monotonic()
    result, _ = _dispatch(
        tmp_path,
        run,
        route="codex:test",
        timeout_s=1,
        policy=FallbackPolicy(max_attempts=1),
    )
    elapsed = time.monotonic() - started
    assert elapsed < 3, elapsed
    assert result.status == "failed"
    if os.name == "nt":
        assert result.reason in ("cleanup_unverifiable", "cleanup_failed")
    else:
        assert result.records[-1].exit_status == "timeout"


def test_real_large_stdin_without_reader_is_bounded():
    started = time.monotonic()
    with pytest.raises((subprocess.TimeoutExpired, dd.ProcessTreeKillError)):
        dd.spawn(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            input="x" * 2_000_000,
            capture_output=True,
            text=True,
            timeout=1,
        )
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("text_mode", [False, True])
def test_real_capture_preserves_binary_utf8_and_stdin(text_mode):
    raw = b"hello\n\xff"
    done = dd.spawn(
        [
            sys.executable,
            "-c",
            "import sys; data=sys.stdin.buffer.read(); sys.stdout.buffer.write(data); sys.stderr.buffer.write(data)",
        ],
        input=raw.decode("utf-8", "replace") if text_mode else raw,
        capture_output=True,
        text=text_mode,
        timeout=2,
    )
    expected = "hello\n\ufffd" if text_mode else raw
    assert done.returncode == 0
    assert done.stdout == done.stderr == expected


def test_extended_length_form_is_not_a_redirection(tmp_path, monkeypatch):
    """Windows returns it while a parallel delegate creates the directory."""
    repo = Path("A:/repo") if os.name == "nt" else tmp_path
    target = repo / "runs" / "x.md"
    seen = {"to": "\\\\?\\" + str(target) if os.name == "nt" else str(target)}
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(seen["to"]))
    assert runner._confined(repo, target) == target
    seen["to"] = str(repo / "elsewhere.md")
    with pytest.raises(ValueError, match="path_redirected"):
        runner._confined(repo, target)
