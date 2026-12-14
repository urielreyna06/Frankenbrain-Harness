"""The attended launcher must route, confirm, log and avoid blind retries."""

import json
import subprocess

from src import workload_run


def test_light_run_launches_assigned_model_and_logs_usage(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Mover botón 5px", encoding="utf-8")
    monkeypatch.setattr(workload_run, "ROOT", tmp_path)
    monkeypatch.setattr(workload_run, "LOG", tmp_path / "runs.jsonl")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(
            command, 0, '{"result":"ok","usage":{"input_tokens":5}}', ""
        )

    code = workload_run.main(
        [
            "--prompt-file",
            str(prompt),
            "--files",
            "1",
            "--signals",
            '{"regression":"none"}',
        ],
        run=fake_run,
    )

    assert code == 0
    assert len(calls) == 1
    assert calls[0][1:5] == ["--model", "haiku", "--effort", "low"]
    assert "Mover botón 5px" not in calls[0]
    event = json.loads(workload_run.LOG.read_text().splitlines()[0])
    assert event["level"] == "trivial"
    assert event["usage"]["input_tokens"] == 5
    assert event["delegations"] is None


def test_child_does_not_inherit_router_pythonpath(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Mover texto", encoding="utf-8")
    monkeypatch.setattr(workload_run, "ROOT", tmp_path)
    monkeypatch.setattr(workload_run, "LOG", tmp_path / "runs.jsonl")
    monkeypatch.setenv("PYTHONPATH", "/example/core")
    seen = []

    def fake_run(command, **kwargs):
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess(command, 0, '{"result":"ok"}', "")

    assert (
        workload_run.main(["--prompt-file", str(prompt), "--files", "1"], run=fake_run)
        == 0
    )
    assert "PYTHONPATH" not in seen[0]


def test_child_env_allowlist_filters_secret_and_keeps_system(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Mover texto", encoding="utf-8")
    monkeypatch.setattr(workload_run, "ROOT", tmp_path)
    monkeypatch.setattr(workload_run, "LOG", tmp_path / "runs.jsonl")
    monkeypatch.setenv("PATH", "/fake-bin")
    monkeypatch.setenv("SYSTEMROOT", "/fake-windows")
    monkeypatch.setenv("PYTHONPATH", "/example/core")
    monkeypatch.setenv("FBK_FAKE_API_TOKEN", "fake-secret-value")
    seen = []

    def fake_run(command, **kwargs):
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess(command, 0, '{"result":"ok"}', "")

    assert (
        workload_run.main(["--prompt-file", str(prompt), "--files", "1"], run=fake_run)
        == 0
    )
    assert seen[0]["SYSTEMROOT"] == "/fake-windows"
    assert seen[0]["PATH"] == "/fake-bin"
    assert "FBK_FAKE_API_TOKEN" not in seen[0]
    assert "PYTHONPATH" not in seen[0]


def test_verify_child_env_uses_same_allowlist(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Mover botón 5px", encoding="utf-8")
    monkeypatch.setattr(workload_run, "ROOT", tmp_path)
    monkeypatch.setattr(workload_run, "LOG", tmp_path / "runs.jsonl")
    monkeypatch.setenv("SYSTEMROOT", "/fake-windows")
    monkeypatch.setenv("FBK_FAKE_API_TOKEN", "fake-secret-value")
    seen = []

    def fake_run(command, **kwargs):
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess(command, 0, '{"result":"ok"}', "")

    code = workload_run.main(
        ["--prompt-file", str(prompt), "--files", "1", "--verify", "pytest", "-q"],
        run=fake_run,
    )

    assert code == 0
    assert len(seen) == 2
    for env in seen:
        assert env["SYSTEMROOT"] == "/fake-windows"
        assert "FBK_FAKE_API_TOKEN" not in env
        assert "PYTHONPATH" not in env


def test_model_served_comes_from_claude_model_usage(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Mover texto", encoding="utf-8")
    monkeypatch.setattr(workload_run, "ROOT", tmp_path)
    monkeypatch.setattr(workload_run, "LOG", tmp_path / "runs.jsonl")

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(
            command,
            0,
            '{"result":"ok","modelUsage":{"claude-haiku-5-5":{"canonicalModel":"claude-haiku-5-5"}}}',
            "",
        )

    assert (
        workload_run.main(["--prompt-file", str(prompt), "--files", "1"], run=fake_run)
        == 0
    )
    event = json.loads(workload_run.LOG.read_text().splitlines()[0])
    assert event["model_served"] == "claude-haiku-5-5"


def test_moderate_run_requires_confirmation(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Agregar endpoint", encoding="utf-8")
    monkeypatch.setattr(workload_run, "ROOT", tmp_path)
    monkeypatch.setattr(workload_run, "LOG", tmp_path / "runs.jsonl")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "{}", "")

    code = workload_run.main(
        ["--prompt-file", str(prompt), "--files", "4"],
        run=fake_run,
        confirm=lambda _message: False,
    )

    assert code == 3
    assert calls == []
    assert not workload_run.LOG.exists()


def test_failure_escalates_once_and_does_not_relaunch(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Corregir validación", encoding="utf-8")
    monkeypatch.setattr(workload_run, "ROOT", tmp_path)
    monkeypatch.setattr(workload_run, "LOG", tmp_path / "runs.jsonl")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(
            command, 1, '{"result":"falló"}', "test failed"
        )

    code = workload_run.main(
        [
            "--prompt-file",
            str(prompt),
            "--files",
            "1",
            "--signals",
            '{"regression":"local"}',
        ],
        run=fake_run,
    )

    assert code == 1
    assert len(calls) == 1
    event = json.loads(workload_run.LOG.read_text().splitlines()[0])
    assert event["escalated_to"] == "moderado"
    assert event["error"] == "test failed"


def test_failed_verification_escalates_without_relaunch(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Mover botón 5px", encoding="utf-8")
    monkeypatch.setattr(workload_run, "ROOT", tmp_path)
    monkeypatch.setattr(workload_run, "LOG", tmp_path / "runs.jsonl")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[0] == "claude":
            return subprocess.CompletedProcess(command, 0, '{"result":"ok"}', "")
        return subprocess.CompletedProcess(command, 1, "", "test failed")

    code = workload_run.main(
        ["--prompt-file", str(prompt), "--files", "1", "--verify", "pytest", "-q"],
        run=fake_run,
    )

    assert code == 1
    assert len(calls) == 2
    event = json.loads(workload_run.LOG.read_text().splitlines()[0])
    assert event["verify_exit_code"] == 1
    assert event["escalated_to"] == "leve"


def test_model_error_flag_is_logged_as_failure(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Mover texto", encoding="utf-8")
    monkeypatch.setattr(workload_run, "ROOT", tmp_path)
    monkeypatch.setattr(workload_run, "LOG", tmp_path / "runs.jsonl")

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 0, '{"is_error":true,"result":"failure"}', ""
        )

    assert (
        workload_run.main(["--prompt-file", str(prompt), "--files", "1"], run=fake_run)
        == 1
    )
    event = json.loads(workload_run.LOG.read_text().splitlines()[0])
    assert event["escalated_to"] == "leve"
    assert event["error"] == "Claude reported is_error"


def test_model_error_does_not_run_verification(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Mover texto", encoding="utf-8")
    monkeypatch.setattr(workload_run, "ROOT", tmp_path)
    monkeypatch.setattr(workload_run, "LOG", tmp_path / "runs.jsonl")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, '{"is_error":true}', "")

    code = workload_run.main(
        ["--prompt-file", str(prompt), "--files", "1", "--verify", "pytest"],
        run=fake_run,
    )
    assert code == 1
    assert len(calls) == 1


def test_timeout_is_logged_and_escalated(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Mover texto", encoding="utf-8")
    monkeypatch.setattr(workload_run, "ROOT", tmp_path)
    monkeypatch.setattr(workload_run, "LOG", tmp_path / "runs.jsonl")

    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    code = workload_run.main(
        ["--prompt-file", str(prompt), "--files", "1", "--timeout", "1"],
        run=fake_run,
    )
    assert code == 124
    event = json.loads(workload_run.LOG.read_text().splitlines()[0])
    assert event["escalated_to"] == "leve"
    assert "tiempo" in event["error"].lower()
