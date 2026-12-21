"""Tests for scheduled local Ollama draft measurement (D061)."""

from __future__ import annotations

import json
from pathlib import Path

from src import local_draft as ld
from src import local_draft_measure as ldm


def test_measure_model_counts_first_try_retry_and_failures():
    commits = [
        ("aaa1111", "diff --git a/a.py b/a.py\n+x = 1\n"),
        ("bbb2222", "diff --git a/b.py b/b.py\n+y = 2\n"),
        ("ccc3333", "diff --git a/c.py b/c.py\n+z = 3\n"),
    ]
    responses = iter(
        [
            "feat(core): add x variable",
            "Bad first line without conventional prefix",
            "fix(core): add y variable",
            "Still invalid 1",
            "Still invalid 2",
        ]
    )

    def fake_gen(prompt: str, model: str, timeout: float) -> str:
        return next(responses)

    res = ldm.measure_model("qwen3:4b", commits, generate_fn=fake_gen)
    assert res["commits"] == 3
    assert res["valid"] == 2
    assert res["first_try_valid"] == 1
    assert res["acceptance_rate"] == round(2 / 3, 3)
    assert res["samples"][0]["first_ok"] is True
    assert res["samples"][1]["retry"] is True and res["samples"][1]["valid"] is True
    assert res["samples"][2]["retry"] is True and res["samples"][2]["valid"] is False


def test_run_measurement_handles_unreachable_ollama(tmp_path: Path):
    def unreachable(_timeout: float) -> list[str]:
        raise ld.OllamaUnreachable("connection refused")

    report = ldm.run_measurement(
        tmp_path,
        ["qwen3:4b"],
        probe_fn=unreachable,
    )
    assert report["status"] == "ollama_unreachable"
    assert report["results"] == []


def test_run_measurement_skips_uninstalled_models_and_measures_installed(
    tmp_path: Path,
):
    commits = [("aaa1111", "diff --git a/a.py b/a.py\n+x = 1\n")]
    report = ldm.run_measurement(
        tmp_path,
        ["qwen3:4b", "missing:model"],
        commits_count=1,
        probe_fn=lambda _t: ["qwen3:4b"],
        fetch_fn=lambda _repo, _n: commits,
        generate_fn=lambda _p, _m, _t: "chore: update a",
    )
    assert report["status"] == "ok"
    assert report["skipped_models"] == ["missing:model"]
    assert len(report["results"]) == 1
    assert report["results"][0]["valid"] == 1


def test_main_skip_if_unreachable_writes_report_and_exits_zero(
    tmp_path: Path, monkeypatch
):
    def fail_probe(_timeout: float) -> list[str]:
        raise ld.OllamaUnreachable("offline")

    monkeypatch.setattr(ldm, "probe_ollama_models", fail_probe)
    out = tmp_path / "measure.json"
    code = ldm.main(["--out", str(out), "--skip-if-unreachable"])
    assert code == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["status"] == "ollama_unreachable"

    # Without --skip-if-unreachable, exits with EXIT_UNREACHABLE (2).
    code_strict = ldm.main([])
    assert code_strict == ld.EXIT_UNREACHABLE


def test_scheduled_ps1_wires_local_draft_measure():
    ps1 = Path(__file__).resolve().parents[1] / "bin" / "fbk-scheduled.ps1"
    text = ps1.read_text(encoding="utf-8")
    assert "src.local_draft_measure" in text
    assert "--skip-if-unreachable" in text


def test_run_measurement_handles_git_error_and_empty_installed_models(tmp_path: Path):
    import subprocess

    def boom(_repo: Path, _n: int):
        raise subprocess.CalledProcessError(128, ["git", "log"])

    report_git = ldm.run_measurement(
        tmp_path,
        ["qwen3:4b"],
        probe_fn=lambda _t: ["qwen3:4b"],
        fetch_fn=boom,
    )
    assert report_git["status"] == "git_error"
    assert report_git["results"] == []

    report_empty = ldm.run_measurement(
        tmp_path,
        ["qwen3:4b"],
        probe_fn=lambda _t: [],
        fetch_fn=lambda _r, _n: [("aaa", "diff")],
    )
    assert report_empty["status"] == "no_matching_models"
    assert report_empty["skipped_models"] == ["qwen3:4b"]
    assert report_empty["results"] == []


def test_local_draft_redacts_pem_key_body_and_url_credentials():
    begin_marker = "-----BEGIN " + "RSA PRIVATE KEY-----"
    end_marker = "-----END " + "RSA PRIVATE KEY-----"
    sample = (
        f"{begin_marker}\n"
        "MIIEowIBAAKCAQEAsecretbody123\n"
        f"{end_marker}\n"
        "dsn = postgres://user:s3cr3tpass@db.internal/app\n"
    )
    redacted = ld.redact(sample)
    assert "MIIEowIBAAKCAQEAsecretbody123" not in redacted
    assert "s3cr3tpass" not in redacted
    assert "postgres://[REDACTED]@db.internal/app" in redacted
