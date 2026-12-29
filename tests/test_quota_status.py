"""Tests for src.quota_status (synthetic data only)."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from src import quota_status as qs

FAKE_EMAIL = "someone@example.invalid"
FAKE_SUBJECT = "999000111222333444555"
FAKE_ACCOUNT_ID = "acct-deadbeef-0000"


def _window(pct: int, desc: str | None = "5:00 p. m.") -> dict:
    return {
        "usedPercent": pct,
        "windowMinutes": 300,
        "resetsAt": 1795989600000,
        "resetDescription": desc,
    }


def _orca_payload() -> dict:
    return {
        "id": FAKE_ACCOUNT_ID,
        "ok": True,
        "result": {
            "codex": {
                "activeAccountId": FAKE_ACCOUNT_ID,
                "systemDefault": {
                    "email": FAKE_EMAIL,
                    "providerAccountId": FAKE_ACCOUNT_ID,
                },
            },
            "rateLimits": {
                "claude": {
                    "session": _window(49),
                    "weekly": _window(7),
                    "status": "ok",
                    "error": None,
                    "planType": "pro",
                },
                "codex": {
                    "session": _window(28),
                    "weekly": _window(90),
                    "status": "ok",
                    "error": None,
                    "planType": "plus",
                },
                "muse": {
                    "session": _window(100, None),
                    "weekly": _window(58, None),
                    "status": "ok",
                    "error": None,
                    "planType": "Muse Code High Usage",
                },
            },
            "antigravity": {
                "accounts": [
                    {
                        "id": FAKE_ACCOUNT_ID,
                        "email": FAKE_EMAIL,
                        "subject": FAKE_SUBJECT,
                    }
                ],
                "currentAccount": {"email": FAKE_EMAIL, "subject": FAKE_SUBJECT},
            },
        },
    }


def _runner(payload: dict, code: int = 0):
    def run(argv: list[str]) -> tuple[int, str]:
        assert argv[1:] == ["account", "list", "--json"]
        return code, json.dumps(payload)

    return run


def test_classification_and_order() -> None:
    rows = {r["agent"]: r for r in qs.collect_orca_quotas(_runner(_orca_payload()))}
    assert rows["claude"]["status"] == "AVAILABLE"
    assert rows["codex"]["status"] == "HIGH_USAGE"
    assert rows["muse"]["status"] == "BLOCKED"
    assert rows["claude"]["session_pct"] == 49
    assert rows["claude"]["weekly_reset"] == "5:00 p. m."
    assert rows["muse"]["session_reset"]  # formatted from resetsAt
    assert qs.recommend_order(list(rows.values())) == ["claude", "codex"]


def test_recommended_order_lowest_weekly_first() -> None:
    payload = _orca_payload()
    limits = payload["result"]["rateLimits"]
    limits["claude"]["weekly"] = _window(60)
    limits["codex"]["weekly"] = _window(10)
    limits["muse"]["session"] = _window(5)
    limits["muse"]["weekly"] = _window(30)
    rows = qs.collect_orca_quotas(_runner(payload))
    assert qs.recommend_order(rows) == ["codex", "muse", "claude"]


def test_classify_boundaries() -> None:
    assert qs.classify(84, 84, "ok") == "AVAILABLE"
    assert qs.classify(85, 0, "ok") == "HIGH_USAGE"
    assert qs.classify(0, 99, "ok") == "HIGH_USAGE"
    assert qs.classify(0, 100, "ok") == "BLOCKED"
    assert qs.classify(10, 10, "unavailable") == "BLOCKED"
    assert qs.classify(None, 10, "ok") == "BLOCKED"


def test_error_status_is_blocked() -> None:
    payload = _orca_payload()
    payload["result"]["rateLimits"]["claude"]["error"] = "boom"
    rows = {r["agent"]: r for r in qs.collect_orca_quotas(_runner(payload))}
    assert rows["claude"]["status"] == "BLOCKED"
    assert rows["claude"]["source_status"] == "error"


def test_no_pii_leak(tmp_path: Path) -> None:
    report = qs.build_report(_runner(_orca_payload()), tmp_path / "missing")
    dumped = json.dumps(report) + qs.render_text(report)
    for secret in (FAKE_EMAIL, FAKE_SUBJECT, FAKE_ACCOUNT_ID, "@"):
        assert secret not in dumped
    assert set(report) == {"agents", "antigravity_local", "recommended_order"}


def test_missing_orca_cli(monkeypatch) -> None:
    monkeypatch.delenv("ORCA_CLI_COMMAND", raising=False)
    monkeypatch.setattr(qs.shutil, "which", lambda _name: None)
    rows = qs.collect_orca_quotas()
    assert [r["status"] for r in rows] == ["BLOCKED"] * 3
    assert rows[0]["source_status"] == "orca-cli-not-found"
    assert qs.recommend_order(rows) == []


def test_runner_failures_are_graceful() -> None:
    def boom(_argv):
        raise FileNotFoundError("orca")

    assert all(r["status"] == "BLOCKED" for r in qs.collect_orca_quotas(boom))
    assert all(
        r["source_status"] == "orca-cli-failed"
        for r in qs.collect_orca_quotas(_runner({}, code=1))
    )
    bad = qs.collect_orca_quotas(lambda _argv: (0, "not json"))
    assert bad[0]["source_status"] == "orca-json-invalid"


def _utc_stamp(day: date, hour: int = 12) -> str:
    local = datetime(day.year, day.month, day.day, hour).astimezone()
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_transcript(brain: Path, conv: str, lines: list[dict]) -> int:
    logs = brain / conv / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    raw = [json.dumps(line) for line in lines]
    (logs / "transcript.jsonl").write_text("\n".join(raw) + "\n", encoding="utf-8")
    return sum(len(r.encode("utf-8")) for r in raw)


def test_agy_today_vs_7d(tmp_path: Path) -> None:
    today = date(2026, 11, 29)
    brain = tmp_path / "brain"
    stamp = _utc_stamp(today)
    today_bytes = _write_transcript(
        brain,
        "conv-a",
        [
            {"type": "USER_INPUT", "created_at": stamp, "content": "hi"},
            {"type": "PLANNER_RESPONSE", "created_at": stamp},
            {"type": "ERROR", "created_at": stamp, "content": "429 RATE_LIMIT hit"},
            {"type": "USER_INPUT", "created_at": stamp, "content": "again"},
        ],
    )
    _write_transcript(
        brain,
        "conv-b",
        [
            {
                "type": "USER_INPUT",
                "created_at": _utc_stamp(date(2026, 11, 25)),
                "content": "quota_exceeded old",
            }
        ],
    )
    _write_transcript(
        brain,
        "conv-c",
        [{"type": "USER_INPUT", "created_at": _utc_stamp(date(2026, 11, 1))}],
    )
    (brain / "no-logs").mkdir()

    usage = qs.collect_agy_local_usage(brain, today)
    assert usage["brain_dir_found"] is True
    assert usage["conversations_today"] == 1
    assert usage["conversations_7d"] == 2
    assert usage["turns_today"] == 2
    assert usage["bytes_today"] == today_bytes
    assert usage["est_tokens_today"] == today_bytes // 4
    assert usage["quota_errors_today"] == 1
    assert usage["provider_pct_exposed"] is False
    assert usage["note"] == qs.AGY_NOTE


def test_agy_missing_dir(tmp_path: Path) -> None:
    usage = qs.collect_agy_local_usage(tmp_path / "nope", date(2026, 11, 29))
    assert usage["brain_dir_found"] is False
    assert usage["conversations_today"] == 0
    assert usage["provider_pct_exposed"] is False


def test_cli_json_and_text(monkeypatch, capsys, tmp_path: Path) -> None:
    original = qs.build_report
    monkeypatch.setattr(
        qs,
        "build_report",
        lambda: original(_runner(_orca_payload()), tmp_path / "missing"),
    )
    assert qs.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["recommended_order"] == ["claude", "codex"]
    assert qs.main([]) == 0
    text = capsys.readouterr().out
    assert "Recommended delegation order" in text
    assert "BLOCKED" in text


def _muse_no_data(payload: dict) -> None:
    payload["result"]["rateLimits"]["muse"] = {
        "status": "unavailable",
        "error": "Muse usage is unavailable.",
        "usageMetadata": {"source": "cli", "failureKind": "usage-unavailable"},
    }


@pytest.mark.parametrize("kind", ["usage-unavailable", "usage-not-reported"])
def test_muse_no_data_is_not_blocked_and_goes_last(kind: str) -> None:
    payload = _orca_payload()
    _muse_no_data(payload)
    muse = payload["result"]["rateLimits"]["muse"]
    muse["usageMetadata"]["failureKind"] = kind
    rows = {r["agent"]: r for r in qs.collect_orca_quotas(_runner(payload))}
    assert rows["muse"]["status"] == "NO_DATA"
    assert rows["muse"]["note"] == qs.NO_DATA_NOTE
    assert qs.recommend_order(list(rows.values())) == ["claude", "codex", "muse"]
    report = qs.build_report(_runner(payload), Path("missing-brain"))
    text = qs.render_text(report)
    assert "SIN DATOS" in text and "aparece tras el primer uso" in text


def test_real_errors_still_blocked() -> None:
    payload = _orca_payload()
    payload["result"]["rateLimits"]["muse"] = {
        "status": "unavailable",
        "error": "auth expired",
        "usageMetadata": {"failureKind": "auth-failed"},
    }
    rows = {r["agent"]: r for r in qs.collect_orca_quotas(_runner(payload))}
    assert rows["muse"]["status"] == "BLOCKED"
    assert "muse" not in qs.recommend_order(list(rows.values()))


# --- compute_width (harvest routing IP-4) ----------------------------------

GIB = 1024**3


def _rows(*statuses: str) -> list[dict]:
    return [{"agent": f"a{i}", "status": s} for i, s in enumerate(statuses)]


def test_compute_width_is_min_of_resources_and_quota() -> None:
    rows = _rows("AVAILABLE", "AVAILABLE", "AVAILABLE")
    assert qs.compute_width(16, 64 * GIB, rows) == {
        "width": 3,
        "resource_width": 8,
        "quota_width": 3,
    }
    assert qs.compute_width(4, 64 * GIB, rows)["width"] == 2
    assert qs.compute_width(16, 4 * GIB, rows)["width"] == 2


def test_compute_width_zero_when_quota_exhausted() -> None:
    rows = _rows("BLOCKED", "HIGH_USAGE")
    assert qs.compute_width(16, 64 * GIB, rows)["width"] == 0


def test_compute_width_unknown_resources_still_at_least_one() -> None:
    assert qs.compute_width(None, None, _rows("AVAILABLE", "NO_DATA"))["width"] == 1


def test_cli_width_flag(monkeypatch, capsys, tmp_path: Path) -> None:
    original = qs.build_report
    monkeypatch.setattr(
        qs,
        "build_report",
        lambda: original(_runner(_orca_payload()), tmp_path / "missing"),
    )
    assert qs.main(["--json", "--width"]) == 0
    assert "width" in json.loads(capsys.readouterr().out)["width"]
    assert qs.main(["--width"]) == 0
    assert "Recommended parallel width" in capsys.readouterr().out
