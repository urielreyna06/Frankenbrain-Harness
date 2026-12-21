"""Tests for deterministic security_check (local SAST, secrets, OSV CVEs, remote alerts, safe-pull)."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest

from src import security_check


class _FakeResponse:
    def __init__(self, payload: dict):
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_ast_sast_detects_dangerous_calls_and_respects_allow_marker():
    code = "\n".join(
        [
            "import os, subprocess, yaml, pickle",
            "eval('1+1')",
            "subprocess.run(['echo'], shell=True)",
            "yaml.load('a: 1')",
            "yaml.load('a: 1', Loader=yaml.SafeLoader)",
            "pickle.loads(b'x')  # security-check: allow",
            "os.system('whoami')",
        ]
    )
    findings = security_check.scan_python_ast(code, "src/sample.py")
    rules = [(f.line, f.rule) for f in findings]
    assert (2, "SEC101") in rules
    assert (3, "SEC103") in rules
    assert (4, "SEC104") in rules
    assert (7, "SEC102") in rules
    assert all(line not in (5, 6) for line, _ in rules)


def test_dependency_cves_pass_and_fail_via_osv_batch(tmp_path):
    (tmp_path / "requirements.txt").write_text(
        "black==26.5.1\n# comment\nPyYAML==6.0.3\n", encoding="utf-8"
    )

    clean = security_check.check_dependency_cves(
        tmp_path,
        opener=lambda _req, timeout=15: _FakeResponse({"results": [{}, {}]}),
    )
    assert clean.status == "PASS"
    assert clean.findings == []

    vuln = security_check.check_dependency_cves(
        tmp_path,
        opener=lambda _req, timeout=15: _FakeResponse(
            {
                "results": [
                    {},
                    {"vulns": [{"id": "GHSA-test-1234", "modified": "2026-01-01"}]},
                ]
            }
        ),
    )
    assert vuln.status == "FAIL"
    assert vuln.findings[0]["package"] == "PyYAML"
    assert vuln.findings[0]["id"] == "GHSA-test-1234"


def test_remote_github_alerts_handles_disabled_and_open_alerts(tmp_path):
    def fake_runner(cmd, **_kwargs):
        endpoint = cmd[2]
        if "dependabot" in endpoint:
            return subprocess.CompletedProcess(
                cmd,
                1,
                "",
                "gh: Dependabot alerts are disabled for this repository. (HTTP 403)",
            )
        if "secret-scanning" in endpoint:
            return subprocess.CompletedProcess(
                cmd,
                1,
                "",
                "gh: Secret scanning is disabled on this repository. (HTTP 404)",
            )
        return subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps(
                [
                    {
                        "number": 7,
                        "state": "open",
                        "rule": {"security_severity_level": "high"},
                    }
                ]
            ),
            "",
        )

    results = security_check.check_remote_github_alerts(
        tmp_path, github_repo="owner/repo", runner=fake_runner
    )
    by_name = {r.name: r for r in results}
    assert by_name["remote-dependabot"].status == "NOT_ENABLED"
    assert by_name["remote-secret-scanning"].status == "NOT_ENABLED"
    assert by_name["remote-code-scanning"].status == "FAIL"
    assert by_name["remote-code-scanning"].findings[0]["number"] == 7


def test_ollama_summary_success_and_fallback_never_change_verdict():
    base = {
        "ok": False,
        "mode": "full",
        "checks": [
            {"name": "sast", "status": "FAIL", "summary": "1 finding", "findings": [{}]}
        ],
    }
    ok_res = security_check.summarize_report(
        base,
        model="qwen3.5:4b",
        opener=lambda _req, timeout=45: _FakeResponse(
            {"response": "Hay 1 hallazgo SAST."}
        ),
    )
    assert ok_res["ok"] is False
    assert ok_res["summary_status"] == "ollama (qwen3.5:4b)"
    assert "1 hallazgo" in ok_res["summary"]

    def boom(_req, timeout=45):
        raise OSError("connection refused")

    fb_res = security_check.summarize_report(base, model="qwen3.5:4b", opener=boom)
    assert fb_res["ok"] is False
    assert fb_res["summary_status"] == "fallback_deterministic"
    assert "summary" not in fb_res


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _init_repo_pair(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    local = tmp_path / "local"
    other = tmp_path / "other"
    remote.mkdir()
    _git(remote, "init", "--bare")

    local.mkdir()
    _git(local, "init")
    _git(local, "config", "user.email", "test@example.com")
    _git(local, "config", "user.name", "Test")
    (local / "src").mkdir()
    (local / "src" / "app.py").write_text("def ok():\n    return 1\n", encoding="utf-8")
    _git(local, "add", ".")
    _git(local, "commit", "-m", "initial")
    _git(local, "remote", "add", "origin", str(remote))
    branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=local,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    _git(local, "push", "-u", "origin", branch)

    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "test@example.com")
    _git(other, "config", "user.name", "Test")
    return local, other


@pytest.mark.parametrize("layer", ["secrets", "sast", "deps-cve", "remote-dependabot"])
@pytest.mark.parametrize("strict", [False, True])
def test_safe_pull_cli_blocks_unavailable(tmp_path, monkeypatch, capsys, layer, strict):
    calls = []

    def git(repo, args):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(security_check, "_run_git", git)

    def result(name):
        status = "UNAVAILABLE" if name == layer else "PASS"
        return security_check.CheckResult(name, status, "test result", [])

    monkeypatch.setattr(
        security_check,
        "check_local_secrets",
        lambda *a, **kw: result("secrets"),
    )
    monkeypatch.setattr(
        security_check,
        "check_local_sast",
        lambda *a, **kw: result("sast"),
    )
    monkeypatch.setattr(
        security_check, "check_dependency_cves", lambda *a, **kw: result("deps-cve")
    )
    monkeypatch.setattr(
        security_check,
        "check_remote_github_alerts",
        lambda *a, **kw: [result("remote-dependabot")],
    )
    args = [
        "--repo",
        str(tmp_path),
        "--safe-pull",
        "--branch",
        "main",
        "--json",
    ]
    code = security_check.main(args + (["--strict-network"] if strict else []))
    report = json.loads(capsys.readouterr().out)
    assert code != 0
    assert report["ok"] is False
    assert report["merged"] is False
    assert report["error"] == f"indeterminate: {layer}"
    assert calls == [["fetch", "origin", "main"]]


def test_security_check_offline_cli_does_not_block_unavailable(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(
        security_check,
        "check_local_secrets",
        lambda *a, **kw: security_check.CheckResult(
            "secrets", "UNAVAILABLE", "error", []
        ),
    )
    assert security_check.main(["--repo", str(tmp_path), "--offline", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_safe_pull_blocks_vulnerable_remote_commit_before_merge(tmp_path):
    local, other = _init_repo_pair(tmp_path)
    head_before = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=local,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    (other / "src" / "bad.py").write_text("eval('danger')\n", encoding="utf-8")
    _git(other, "add", ".")
    _git(other, "commit", "-m", "introduce eval")
    _git(other, "push")

    code, report = security_check.safe_pull(local, offline=True)
    head_after = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=local,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    assert code == 1
    assert report["ok"] is False
    assert report["merged"] is False
    assert head_after == head_before
    assert not (local / "src" / "bad.py").exists()


def test_safe_pull_merges_clean_remote_commit(tmp_path):
    local, other = _init_repo_pair(tmp_path)
    (other / "src" / "good.py").write_text(
        "def clean():\n    return 2\n", encoding="utf-8"
    )
    _git(other, "add", ".")
    _git(other, "commit", "-m", "add clean module")
    _git(other, "push")

    code, report = security_check.safe_pull(local, offline=True)
    assert code == 0
    assert report["ok"] is True
    assert report["merged"] is True
    assert (local / "src" / "good.py").exists()


def test_safe_pull_blocks_incoming_secret_before_merge(tmp_path):
    local, other = _init_repo_pair(tmp_path)
    secret_line = "-----BEGIN PRIVATE KEY-----\n"  # secrets-gate: allow
    (other / "leak.txt").write_text(secret_line, encoding="utf-8")
    _git(other, "add", ".")
    _git(other, "commit", "-m", "accidental key")
    _git(other, "push")

    code, report = security_check.safe_pull(local, offline=True)
    assert code == 1
    assert report["ok"] is False
    assert report["merged"] is False
    assert not (local / "leak.txt").exists()


def test_dependency_cves_waiver_active_expired_and_malformed(tmp_path):
    import datetime as dt

    (tmp_path / "requirements.txt").write_text("black==26.5.1\n", encoding="utf-8")
    waiver_file = tmp_path / "config" / "security-ignore.json"
    waiver_file.parent.mkdir(parents=True)
    waiver_file.write_text(
        json.dumps(
            {
                "waivers": [
                    {
                        "id": "GHSA-cg8m-r9f2-5wm2",
                        "package": "black",
                        "version": "26.5.1",
                        "reason": "Action-only advisory; CLI used",
                        "expires_at": "2027-03-13",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    osv_resp = lambda _req, timeout=15: _FakeResponse(
        {
            "results": [
                {"vulns": [{"id": "GHSA-cg8m-r9f2-5wm2", "modified": "2026-10-22"}]}
            ]
        }
    )

    waived = security_check.check_dependency_cves(
        tmp_path, opener=osv_resp, today=dt.date(2026, 12, 13)
    )
    assert waived.status == "PASS"
    assert "1 waived" in waived.summary

    expired = security_check.check_dependency_cves(
        tmp_path, opener=osv_resp, today=dt.date(2027, 4, 1)
    )
    assert expired.status == "FAIL"
    assert "expired" in expired.summary.lower()

    waiver_file.write_text("{not-json", encoding="utf-8")
    malformed = security_check.check_dependency_cves(
        tmp_path, opener=osv_resp, today=dt.date(2026, 12, 13)
    )
    assert malformed.status == "FAIL"
    assert "Malformed" in malformed.summary


def test_ollama_payload_whitelist_excludes_findings_details():
    sent_payloads = []

    def capture_opener(req, timeout=45):
        sent_payloads.append(json.loads(req.data.decode("utf-8")))
        return _FakeResponse({"response": "Resumen ok."})

    report = {
        "ok": False,
        "mode": "full",
        "checks": [
            {
                "name": "secrets",
                "status": "FAIL",
                "summary": "1 finding",
                "findings": [
                    {"path": "secret_file.env", "line": 4, "kind": "openai-key"}
                ],
            }
        ],
    }
    security_check.summarize_report(report, opener=capture_opener)
    prompt = sent_payloads[0]["prompt"]
    assert "secret_file.env" not in prompt
    assert '"finding_count": 1' in prompt


def test_remote_github_generic_404_is_unavailable_not_not_enabled(tmp_path):
    def fake_runner(cmd, **_kwargs):
        return subprocess.CompletedProcess(cmd, 1, "", "gh: Not Found (HTTP 404)")

    results = security_check.check_remote_github_alerts(
        tmp_path, github_repo="owner/typo-repo", runner=fake_runner
    )
    assert all(r.status == "UNAVAILABLE" for r in results)


def test_working_tree_secrets_scans_modified_tracked_file_on_disk(tmp_path):
    local, _ = _init_repo_pair(tmp_path)
    secret_line = "-----BEGIN PRIVATE KEY-----\n"  # secrets-gate: allow
    (local / "src" / "app.py").write_text(secret_line, encoding="utf-8")
    res = security_check.check_local_secrets(local)
    assert res.status == "FAIL"
    assert res.findings[0]["path"] == "src/app.py"


def test_safe_pull_aborts_merge_on_conflict(tmp_path):
    local, other = _init_repo_pair(tmp_path)
    (other / "src" / "app.py").write_text("def ok():\n    return 2\n", encoding="utf-8")
    _git(other, "add", ".")
    _git(other, "commit", "-m", "remote change")
    _git(other, "push")

    (local / "src" / "app.py").write_text("def ok():\n    return 3\n", encoding="utf-8")
    _git(local, "add", ".")
    _git(local, "commit", "-m", "local conflict")

    code, report = security_check.safe_pull(local, offline=True)
    assert code == 1
    assert report["ok"] is False
    assert report["merged"] is False
    mh = subprocess.run(
        ["git", "rev-parse", "--git-path", "MERGE_HEAD"],
        cwd=local,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert not (local / mh).exists()
