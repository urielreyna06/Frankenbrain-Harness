import json

import pytest

from src import harvest_ip_ledger as ledger


def _ip(
    ip_id="n/IP-1",
    status="pending",
    evidence=(),
    repo="o/r",
    title="t",
    trigger_when=None,
):
    row = {
        "id": ip_id,
        "harvest_note": "vault/10_Specs/arquitectura/n.md",
        "repo": repo,
        "title": title,
        "status": status,
        "evidence": list(evidence),
        "notes": "",
    }
    if trigger_when is not None:
        row["trigger_when"] = trigger_when
    return row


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


def test_trigger_when_valid_and_backward_compatible():
    for required in ("frontend", "auth", "pdf", "db"):
        assert required in ledger.TRIGGER_DOMAINS
    ips = ledger.validate_ledger(
        _data(
            _ip("n/IP-1", "pending"),
            _ip("n/IP-2", "pending", trigger_when=["frontend", "pdf"]),
        )
    )
    assert ips[0].trigger_when == ()
    assert ips[1].trigger_when == ("frontend", "pdf")


@pytest.mark.parametrize(
    "bad_value",
    [
        "frontend",
        123,
        {"frontend": True},
        None,
        [],
        ["unknown"],
        ["frontend", "mobile"],
        [123],
    ],
)
def test_trigger_when_rejects_invalid_values(bad_value):
    row = _ip("n/IP-1", "pending")
    row["trigger_when"] = bad_value
    with pytest.raises(ValueError, match="trigger_when"):
        ledger.validate_ledger(_data(row))


@pytest.mark.parametrize(
    "status,evidence",
    [
        ("implemented", ["abc1234"]),
        ("partial", ["src/foo.py"]),
        ("rejected", []),
        ("superseded", []),
    ],
)
def test_trigger_when_rejected_on_non_pending_statuses(status, evidence):
    row = _ip("n/IP-1", status=status, evidence=evidence, trigger_when=["frontend"])
    with pytest.raises(ValueError, match="trigger_when"):
        ledger.validate_ledger(_data(row))


def test_dormant_ips_filters_by_domain_and_accepts_dict_or_list():
    raw = _data(
        _ip(
            "n/IP-1",
            "pending",
            repo="a/ui",
            title="UI audit",
            trigger_when=["frontend"],
        ),
        _ip(
            "n/IP-2",
            "pending",
            repo="a/docs",
            title="PDF conv",
            trigger_when=["pdf", "frontend"],
        ),
        _ip("n/IP-3", "pending", repo="a/core", title="No trigger"),
        _ip("n/IP-4", "implemented", evidence=["abc1234"], title="Done"),
    )
    ips = ledger.validate_ledger(raw)

    fe = ledger.dormant_ips(ips, "frontend")
    assert [item.id for item in fe] == ["n/IP-1", "n/IP-2"]
    assert [item.id for item in ledger.dormant_ips(raw, "pdf")] == ["n/IP-2"]
    assert ledger.dormant_ips(ips, "auth") == []

    with pytest.raises(ValueError, match="unknown trigger domain"):
        ledger.dormant_ips(ips, "unknown")


def test_main_trigger_cli_lists_matches_and_exits_zero_when_empty(tmp_path, capsys):
    path = tmp_path / "ledger.json"
    path.write_text(
        json.dumps(
            _data(
                _ip(
                    "ui/IP-4",
                    "pending",
                    repo="pbakaus/impeccable",
                    title="Separar audit de critique en UI",
                    trigger_when=["frontend"],
                ),
                _ip("core/IP-1", "pending", title="Sin trigger"),
            )
        ),
        encoding="utf-8",
    )

    assert ledger.main(["--ledger", str(path), "--trigger", "frontend"]) == 0
    out = capsys.readouterr().out
    assert "Harvest IPs dormidos para frontend (1):" in out
    assert "ui/IP-4" in out
    assert "pbakaus/impeccable" in out
    assert "Separar audit de critique en UI" in out

    assert ledger.main(["--ledger", str(path), "--trigger", "auth"]) == 0
    out_empty = capsys.readouterr().out
    assert "Harvest IPs dormidos para auth: ninguno" in out_empty

    with pytest.raises(SystemExit) as exc_info:
        ledger.main(["--ledger", str(path), "--trigger", "unknown"])
    assert exc_info.value.code != 0


def test_main_require_triggers_rejects_untriaged_pending(tmp_path, capsys):
    path = tmp_path / "ledger.json"
    path.write_text(
        json.dumps(
            _data(
                _ip("ok/IP-1", "pending", trigger_when=["ci"]),
                _ip("miss/IP-2", "pending"),
            )
        ),
        encoding="utf-8",
    )
    assert ledger.main(["--check", "--require-triggers", "--ledger", str(path)]) == 1
    out = capsys.readouterr().out
    assert "miss/IP-2" in out

    path.write_text(
        json.dumps(_data(_ip("ok/IP-1", "pending", trigger_when=["ci"]))),
        encoding="utf-8",
    )
    assert ledger.main(["--check", "--require-triggers", "--ledger", str(path)]) == 0


def test_real_vault_ledger_has_no_untriaged_pending():
    assert ledger.main(["--check", "--require-triggers"]) == 0
