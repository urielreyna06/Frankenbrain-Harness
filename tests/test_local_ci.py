"""The local Done gate runs every check and reports one stable verdict."""

import json
import os
import subprocess

import pytest

from src import local_ci


def _repo(tmp_path, *, has_diff_guard=True):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "vault" / "10_Specs" / "arquitectura").mkdir(parents=True)
    (repo / "vault" / "10_Specs" / "arquitectura" / "lesson-memory.json").write_text(
        "{}", encoding="utf-8"
    )
    (
        repo / "vault" / "10_Specs" / "arquitectura" / "harvest-ip-ledger.json"
    ).write_text('{"schema_version": "1", "ips": []}', encoding="utf-8")
    (repo / "vault" / "10_Specs" / "arquitectura" / "harvest-manifest.json").write_text(
        '{"schema_version": "1", "pieces": []}', encoding="utf-8"
    )
    if has_diff_guard:
        (repo / "src" / "diff_guard.py").touch()
    return repo


def test_all_pass_emits_clean_json_and_exits_zero(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    commands = []

    def fake_run(command, **kwargs):
        commands.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "ok\n", "")

    monkeypatch.setattr(local_ci.subprocess, "run", fake_run)
    assert local_ci.main(["--fast", "--json", "--repo", str(repo)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    assert report["mode"] == "fast"
    assert [check["status"] for check in report["checks"]] == ["PASS"] * 11
    assert len(commands) == 11
    assert all(kwargs["encoding"] == "utf-8" for _, kwargs in commands)
    assert all(kwargs["errors"] == "replace" for _, kwargs in commands)


def test_failure_keeps_running_and_prints_fix(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        code = 1 if "src.lesson_memory" in command else 0
        return subprocess.CompletedProcess(command, code, "", "invalid store\n")

    monkeypatch.setattr(local_ci.subprocess, "run", fake_run)
    assert local_ci.main(["--repo", str(repo)]) == 1
    output = capsys.readouterr().out
    assert "lesson-memory" in output
    assert "FAIL" in output
    assert "PASS" in output
    assert "fix:" in output
    assert len(commands) == 11


def test_utf8_accents_and_crlf_output_are_safe(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "revisión\r\n", "línea rota\r\n")

    monkeypatch.setattr(local_ci.subprocess, "run", fake_run)
    assert local_ci.main(["--json", "--repo", str(repo)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert "revisión" in report["checks"][0]["output"]
    assert "línea rota" in report["checks"][0]["output"]


def test_missing_diff_guard_is_skip(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path, has_diff_guard=False)
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(local_ci.subprocess, "run", fake_run)
    assert local_ci.main(["--json", "--repo", str(repo)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["checks"][5]["status"] == "SKIP"
    assert len(commands) == 10


def _statuses(tmp_path, monkeypatch, capsys, fake_run, repo=None):
    repo = repo or _repo(tmp_path)
    monkeypatch.setattr(local_ci.subprocess, "run", fake_run)
    code = local_ci.main(["--fast", "--json", "--repo", str(repo)])
    report = json.loads(capsys.readouterr().out)
    return code, report, {c["name"]: c["status"] for c in report["checks"]}


def test_zero_tests_collected_is_no_coverage_and_fails(tmp_path, monkeypatch, capsys):
    def fake_run(command, **kwargs):
        if "pytest" in command:
            return subprocess.CompletedProcess(command, 5, "no tests ran in 0.01s", "")
        return subprocess.CompletedProcess(command, 0, "ok", "")

    code, report, st = _statuses(tmp_path, monkeypatch, capsys, fake_run)
    assert st["pytest"] == "NO_COVERAGE"
    assert report["ok"] is False
    assert code == 1


def test_zero_selected_exit_zero_is_still_no_coverage(tmp_path, monkeypatch, capsys):
    def fake_run(command, **kwargs):
        out = "4 deselected in 0.4s; 0 selected" if "pytest" in command else "ok"
        return subprocess.CompletedProcess(command, 0, out, "")

    code, _, st = _statuses(tmp_path, monkeypatch, capsys, fake_run)
    assert st["pytest"] == "NO_COVERAGE"
    assert code == 1


def test_black_without_files_and_empty_vault_are_no_coverage(
    tmp_path, monkeypatch, capsys
):
    def fake_run(command, **kwargs):
        if "src.vault_links" in command:
            return subprocess.CompletedProcess(command, 0, "Audited 0 note(s)", "")
        if any("black" in part for part in command):
            msg = "No Python files are present to be formatted. Nothing to do."
            return subprocess.CompletedProcess(command, 0, "", msg)
        return subprocess.CompletedProcess(command, 0, "ok", "")

    code, _, st = _statuses(tmp_path, monkeypatch, capsys, fake_run)
    assert st["vault-links"] == "NO_COVERAGE"
    assert st["black"] == "NO_COVERAGE"
    assert code == 1


def test_missing_lesson_store_is_no_coverage(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    store = repo / "vault" / "10_Specs" / "arquitectura" / "lesson-memory.json"
    store.unlink()

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, "ok", "")

    code, _, st = _statuses(tmp_path, monkeypatch, capsys, fake_run, repo)
    assert st["lesson-memory"] == "NO_COVERAGE"
    assert code == 1


def test_missing_harvest_files_are_no_coverage(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    arquitectura = repo / "vault" / "10_Specs" / "arquitectura"
    (arquitectura / "harvest-ip-ledger.json").unlink()
    (arquitectura / "harvest-manifest.json").unlink()

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, "ok", "")

    code, _, st = _statuses(tmp_path, monkeypatch, capsys, fake_run, repo)
    assert st["harvest-ledger"] == "NO_COVERAGE"
    assert st["harvest-manifest"] == "NO_COVERAGE"
    assert code == 1


def test_harvest_validator_failure_is_fail(tmp_path, monkeypatch, capsys):
    def fake_run(command, **kwargs):
        bad = "src.harvest_ip_ledger" in command
        return subprocess.CompletedProcess(command, int(bad), "INVALID ledger", "")

    code, _, st = _statuses(tmp_path, monkeypatch, capsys, fake_run)
    assert st["harvest-ledger"] == "FAIL"
    assert st["harvest-manifest"] == "PASS"
    assert code == 1


def test_normal_run_and_empty_diff_stay_pass(tmp_path, monkeypatch, capsys):
    def fake_run(command, **kwargs):
        outputs = {
            "src.diff_guard": "diff_guard: CLEAN (0 finding(s))",
            "src.secrets_gate": "secrets-gate: 0 findings.",
            "src.vault_links": "Audited 415 note(s) (415 loaded) under vault.",
            "pytest": "12 passed in 1.0s",
        }
        out = next((v for k, v in outputs.items() if k in command), "ok")
        return subprocess.CompletedProcess(command, 0, out, "")

    code, _, st = _statuses(tmp_path, monkeypatch, capsys, fake_run)
    assert set(st.values()) == {"PASS"}
    assert code == 0


def test_table_and_summary_show_no_coverage(tmp_path, monkeypatch, capsys):
    def fake_run(command, **kwargs):
        rc = 5 if "pytest" in command else 0
        return subprocess.CompletedProcess(command, rc, "no tests ran", "")

    monkeypatch.setattr(local_ci.subprocess, "run", fake_run)
    assert local_ci.main(["--repo", str(_repo(tmp_path))]) == 1
    out = capsys.readouterr().out
    assert "NO_COVERAGE" in out
    assert "1 NO_COVERAGE" in out


def _gate_status(tmp_path, monkeypatch, capsys, gate_code):
    def fake_run(command, **kwargs):
        rc = gate_code if "src.measurable_gate" in command else 0
        return subprocess.CompletedProcess(command, rc, "gate out", "")

    return _statuses(tmp_path / str(gate_code), monkeypatch, capsys, fake_run)


def test_measurable_gate_check_exists_and_uses_current_interpreter(
    tmp_path, monkeypatch, capsys
):
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "ok", "")

    _statuses(tmp_path, monkeypatch, capsys, fake_run)
    gate = [c for c in commands if "src.measurable_gate" in c]
    assert len(gate) == 1
    assert gate[0][0] == local_ci._interpreter()


def test_measurable_gate_exit_codes_map_to_statuses(tmp_path, monkeypatch, capsys):
    code, _, st = _gate_status(tmp_path, monkeypatch, capsys, 0)
    assert st["measurable-gate"] == "PASS" and code == 0
    code, _, st = _gate_status(tmp_path, monkeypatch, capsys, 1)
    assert st["measurable-gate"] == "FAIL" and code == 1
    code, report, st = _gate_status(tmp_path, monkeypatch, capsys, 2)
    assert st["measurable-gate"] == "NO_COVERAGE"
    assert report["ok"] is False and code == 1


def test_local_ci_black_falls_back_to_python_module_when_exe_missing(
    tmp_path, monkeypatch
):
    """When black.exe is absent next to sys.executable, local_ci uses `python -m black`."""
    from src import local_ci

    fake_py = tmp_path / "python.exe"
    fake_py.write_text("", encoding="utf-8")
    monkeypatch.setattr(local_ci.sys, "executable", str(fake_py))

    recorded: list[list[str]] = []

    def fake_run(name, cmd, cwd, fix, **_kwargs):
        if name == "black":
            recorded.append(list(cmd))
        return local_ci.Check(name=name, status="PASS", command=cmd, output="", fix=fix)

    monkeypatch.setattr(local_ci, "_run", fake_run)
    local_ci.run_checks(tmp_path, tmp_path / "vault", "fast")
    assert recorded == [
        [str(fake_py.resolve()), "-m", "black", "--check", "src", "tests"]
    ]


def test_privacy_guard_check_is_wired_and_maps_exit_codes(
    tmp_path, monkeypatch, capsys
):
    commands = []

    def fake_pass(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "ok", "")

    code, _, st = _statuses(tmp_path / "pass", monkeypatch, capsys, fake_pass)
    assert st["privacy-guard"] == "PASS" and code == 0
    pg = [c for c in commands if "src.privacy_guard" in c]
    assert len(pg) == 1
    assert "--root" in pg[0]

    def fake_fail(command, **kwargs):
        rc = 1 if "src.privacy_guard" in command else 0
        return subprocess.CompletedProcess(command, rc, "FAIL: privacy-guard", "")

    code, report, st = _statuses(tmp_path / "fail", monkeypatch, capsys, fake_fail)
    assert st["privacy-guard"] == "FAIL"
    assert report["ok"] is False and code == 1


def test_print_table_is_safe_on_cp1252_console(monkeypatch):
    import io

    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    monkeypatch.setattr(local_ci.sys, "stdout", stream)
    check = local_ci.Check("pytest", "FAIL", ["pytest"], "bad � — output", "fix it")
    local_ci._print_table([check], "fast")
    stream.flush()
    assert b"bad" in raw.getvalue()


@pytest.mark.skipif(os.name == "nt", reason="POSIX venvs symlink the interpreter")
def test_local_ci_keeps_symlinked_venv_interpreter(tmp_path, monkeypatch):
    system_py = tmp_path / "usr" / "python3"
    system_py.parent.mkdir()
    system_py.write_text("", encoding="utf-8")
    venv_py = tmp_path / "venv" / "python"
    venv_py.parent.mkdir()
    venv_py.symlink_to(system_py)
    monkeypatch.setattr(local_ci.sys, "executable", str(venv_py))
    assert local_ci._interpreter("nt") == str(system_py.resolve())
    recorded: list[list[str]] = []

    def fake_run(name, cmd, cwd, fix, **_kwargs):
        recorded.append(list(cmd))
        return local_ci.Check(name=name, status="PASS", command=cmd, output="", fix=fix)

    monkeypatch.setattr(local_ci, "_run", fake_run)
    local_ci.run_checks(tmp_path, tmp_path / "vault", "fast")
    python_commands = [cmd for cmd in recorded if "-m" in cmd]
    assert python_commands
    assert all(cmd[0] == str(venv_py) for cmd in python_commands)
