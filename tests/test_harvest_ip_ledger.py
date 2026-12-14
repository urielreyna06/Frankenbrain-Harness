import json

import pytest

from src import harvest_ip_ledger as ledger


def _ip(ip_id="n/IP-1", status="pending", evidence=(), repo="o/r"):
    return {
        "id": ip_id,
        "harvest_note": "vault/10_Specs/arquitectura/n.md",
        "repo": repo,
        "title": "t",
        "status": status,
        "evidence": list(evidence),
        "notes": "",
    }


def _data(*ips):
    return {"schema_version": "1", "ips": list(ips)}


def test_valid_ledger_parses_and_summarizes():
    ips = ledger.validate_ledger(
        _data(
            _ip("n/IP-1", "implemented", ["abc1234"]),
            _ip("n/IP-2", "pending"),
            _ip("m/IP-1", "rejected", repo="x/y"),
        )
    )
    summary = ledger.summarize(ips)
    assert summary["total"] == 3
    assert summary["by_status"]["implemented"] == 1
    assert summary["by_status"]["pending"] == 1
    assert summary["by_repo"]["o/r"]["pending"] == 1
    assert summary["by_repo"]["x/y"]["rejected"] == 1


def test_invalid_status_is_rejected():
    with pytest.raises(ValueError, match="status"):
        ledger.validate_ledger(_data(_ip(status="done")))


@pytest.mark.parametrize("status", ["implemented", "partial"])
def test_claimed_work_without_evidence_is_invalid(status):
    with pytest.raises(ValueError, match="evidence"):
        ledger.validate_ledger(_data(_ip(status=status)))


def test_duplicate_ids_are_rejected():
    with pytest.raises(ValueError, match="duplicate"):
        ledger.validate_ledger(_data(_ip("n/IP-1"), _ip("n/IP-1")))


def test_wrong_schema_version_and_missing_field_are_rejected():
    with pytest.raises(ValueError, match="schema_version"):
        ledger.validate_ledger({"schema_version": "2", "ips": []})
    broken = _ip()
    del broken["title"]
    with pytest.raises(ValueError, match="title"):
        ledger.validate_ledger(_data(broken))


def test_main_check_reports_invalid_and_valid(tmp_path, capsys):
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(_data(_ip(status="implemented"))), encoding="utf-8")
    assert ledger.main(["--check", "--ledger", str(path)]) == 1
    assert "INVALID" in capsys.readouterr().out

    path.write_text(json.dumps(_data(_ip("n/IP-1", "pending"))), encoding="utf-8")
    assert ledger.main(["--check", "--ledger", str(path)]) == 0
    assert "1 IP(s)" in capsys.readouterr().out
    assert ledger.main(["--ledger", str(tmp_path / "missing.json")]) == 1
