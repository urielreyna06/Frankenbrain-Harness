"""Tests for scheduled unattended harvest refresh (D012, Rules 8-9)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from src import harvest_refresh as hr
from src import lane_runner
from src.harvest_ip_ledger import IP, load_ledger
from src.harvest_manifest import Harvest, Piece, Source


def _piece(piece_id: str = "foo", repo: str = "o/foo") -> Piece:
    return Piece(
        id=piece_id,
        kind="tooling",
        source=Source(repo=repo, pin="1.0.0", license="MIT"),
        harvest=Harvest(
            local_path="src/foo.py",
            base_path=None,
            base_commit=None,
            adopted="2026-12-01",
            status="pinned",
        ),
        provenance_gap=False,
    )


def _ip(
    ip_id: str = "n/IP-1",
    status: str = "pending",
    evidence: tuple[str, ...] = (),
    trigger_when: tuple[str, ...] = (),
    notes: str = "",
) -> IP:
    return IP(
        id=ip_id,
        harvest_note="vault/10_Specs/arquitectura/n.md",
        repo="o/r",
        title="Title",
        status=status,
        evidence=evidence,
        notes=notes,
        trigger_when=trigger_when,
    )


def test_classify_open_ip_respects_rule9_and_excludes_closed():
    untriaged = hr.classify_open_ip(_ip("n/1", status="pending", trigger_when=()))
    assert untriaged is not None
    assert untriaged.verdict == "Untriaged"
    assert untriaged.operator_approval_required is False

    deferred = hr.classify_open_ip(
        _ip("n/2", status="pending", trigger_when=("frontend",)),
        active_domains=frozenset({"ci"}),
    )
    assert deferred is not None
    assert deferred.verdict == "Deferred"
    assert deferred.recommended_action == "none"
    assert deferred.gate == "none"

    # Rule 9: an active pending IP is an Adapt *candidate* (advisor-gated),
    # staying Deferred until actually installed and verified.
    candidate = hr.classify_open_ip(
        _ip("n/3", status="pending", trigger_when=("ci",)),
        active_domains=frozenset({"ci"}),
    )
    assert candidate is not None
    assert candidate.verdict == "Deferred"
    assert candidate.recommended_action == "Adapt"
    assert candidate.gate == "advisor_gate"
    assert candidate.operator_approval_required is False

    # Closed statuses are excluded from open proposals.
    assert hr.classify_open_ip(_ip("n/4", status="rejected", notes="skip")) is None
    assert (
        hr.classify_open_ip(_ip("n/5", status="implemented", evidence=("abc",))) is None
    )
    assert hr.classify_open_ip(_ip("n/6", status="superseded")) is None


def test_classify_upstream_items_routes_installs_through_advisor_gate(tmp_path: Path):
    upstreams = tmp_path / "upstreams"
    upstreams.mkdir()
    payload = {
        "date": "2026-12-21",
        "items": [
            {
                "id": "foo",
                "repo": "o/foo",
                "current": "1.0.0",
                "latest": "1.0.1",
                "verdict": "lista",
            },
            {
                "id": "bar",
                "repo": "o/bar",
                "current": "1.0.0",
                "latest": "2.0.0",
                "verdict": "revisar",
            },
            {
                "id": "baz",
                "repo": "o/baz",
                "current": "1.0.0",
                "latest": "1.0.0",
                "verdict": "sin cambios",
            },
            {
                "id": "bad",
                "repo": "o/bad",
                "current": "1.0.0",
                "latest": "1.1.0",
                "verdict": "detenida",
            },
        ],
    }
    (upstreams / "2026-12-21.json").write_text(json.dumps(payload), encoding="utf-8")

    proposals = hr.classify_upstream_items([_piece("foo")], upstreams)
    by_id = {p.id: p for p in proposals}
    assert set(by_id) == {
        "refresh/foo/1.0.1",
        "refresh/bar/2.0.0",
        "refresh/bad/1.1.0",
    }
    assert by_id["refresh/foo/1.0.1"].verdict == "Deferred"
    assert by_id["refresh/foo/1.0.1"].recommended_action == "Adapt"
    assert by_id["refresh/foo/1.0.1"].gate == "advisor_gate"
    assert by_id["refresh/foo/1.0.1"].operator_approval_required is False
    assert by_id["refresh/bar/2.0.0"].verdict == "Deferred"
    assert by_id["refresh/bar/2.0.0"].gate == "advisor_gate"
    assert by_id["refresh/bad/1.1.0"].verdict == "Skip"


def test_sync_ledger_opens_new_proposals_idempotently(tmp_path: Path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "pieces": [
                    {
                        "id": "foo",
                        "kind": "reference",
                        "source": {"repo": "o/foo", "pin": None, "license": "MIT"},
                        "harvest": {"status": "not_installed"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    ledger_path = tmp_path / "ledger.json"
    ledger_path.write_text(
        json.dumps({"schema_version": "1", "ips": []}), encoding="utf-8"
    )
    upstreams = tmp_path / "upstreams"
    upstreams.mkdir()
    (upstreams / "2026-12-21.json").write_text(
        json.dumps(
            {
                "date": "2026-12-21",
                "items": [
                    {
                        "id": "foo",
                        "repo": "o/foo",
                        "current": "1.0.0",
                        "latest": "1.0.1",
                        "verdict": "lista",
                    },
                    {
                        "id": "bad",
                        "repo": "o/bad",
                        "current": "1.0.0",
                        "latest": "1.1.0",
                        "verdict": "detenida",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    args = [
        "--manifest",
        str(manifest),
        "--ledger",
        str(ledger_path),
        "--upstreams-dir",
        str(upstreams),
        "--out-dir",
        str(out_dir),
        "--sync-ledger",
        "--fail-on-untriaged",
    ]
    assert hr.main(args) == 0
    ips = load_ledger(ledger_path)
    by_id = {ip.id: ip for ip in ips}
    assert by_id["refresh/foo/1.0.1"].status == "pending"
    assert by_id["refresh/foo/1.0.1"].trigger_when == ("ci",)
    assert by_id["refresh/bad/1.1.0"].status == "rejected"

    # Second run is idempotent: no duplicates added, and report excludes closed
    # ledger entries and never duplicates synced entries.
    assert hr.main(args) == 0
    assert len(load_ledger(ledger_path)) == 2

    report_files = list(out_dir.glob("*.json"))
    assert len(report_files) == 1
    report = json.loads(report_files[0].read_text(encoding="utf-8"))
    prop_ids = [p["id"] for p in report["proposals"]]
    assert len(prop_ids) == len(set(prop_ids))
    assert prop_ids == ["refresh/foo/1.0.1"]
    assert "refresh/bad/1.1.0" not in prop_ids

    # Once refresh/foo/1.0.1 is closed in the ledger, it must not reappear.
    raw_ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    for row in raw_ledger["ips"]:
        if row["id"] == "refresh/foo/1.0.1":
            row["status"] = "implemented"
            row["evidence"] = ["abc1234"]
            row.pop("trigger_when", None)
    ledger_path.write_text(json.dumps(raw_ledger, indent=2), encoding="utf-8")

    assert hr.main(args) == 0
    report_after = json.loads(report_files[0].read_text(encoding="utf-8"))
    assert report_after["proposals"] == []


def test_main_enforces_fail_on_untriaged(tmp_path: Path, capsys):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"schema_version": "1", "pieces": []}), encoding="utf-8"
    )
    ledger_bad = tmp_path / "ledger_bad.json"
    ledger_bad.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "ips": [
                    {
                        "id": "n/IP-2",
                        "harvest_note": "n.md",
                        "repo": "o/r",
                        "title": "t",
                        "status": "pending",
                        "evidence": [],
                        "notes": "",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    code_bad = hr.main(
        [
            "--manifest",
            str(manifest),
            "--ledger",
            str(ledger_bad),
            "--upstreams-dir",
            str(tmp_path / "no-upstreams"),
            "--dry-run",
            "--fail-on-untriaged",
        ]
    )
    assert code_bad == 2
    assert "n/IP-2" in capsys.readouterr().out


def test_real_vault_harvest_refresh_passes_without_untriaged(tmp_path: Path):
    code = hr.main(["--dry-run", "--fail-on-untriaged", "--out-dir", str(tmp_path)])
    assert code == 0


def test_scheduled_ps1_runs_harvest_refresh():
    ps1 = Path(__file__).resolve().parents[1] / "bin" / "fbk-scheduled.ps1"
    text = ps1.read_text(encoding="utf-8")
    assert "src.harvest_refresh" in text
    assert "--fail-on-untriaged" in text
    assert "--sync-ledger" in text


def test_harvest_refresh_default_output_is_gitignored_and_leaves_lane_clean(
    tmp_path: Path,
):
    """Generated weekly harvest reports must not trigger lane_runner aborted-dirty-main."""
    repo_root = Path(__file__).resolve().parents[1]
    rel_out = hr.DEFAULT_OUT_DIR.relative_to(repo_root)

    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    (fake_repo / ".gitignore").write_text(
        (repo_root / ".gitignore").read_text(encoding="utf-8"), encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q", "-b", "master", str(fake_repo)], check=True)
    subprocess.run(
        ["git", "-C", str(fake_repo), "config", "user.name", "Test"], check=True
    )
    subprocess.run(
        ["git", "-C", str(fake_repo), "config", "user.email", "t@example.com"],
        check=True,
    )
    subprocess.run(["git", "-C", str(fake_repo), "add", ".gitignore"], check=True)
    subprocess.run(
        ["git", "-C", str(fake_repo), "commit", "-q", "-m", "init"], check=True
    )

    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"schema_version": "1", "pieces": []}), encoding="utf-8"
    )
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"schema_version": "1", "ips": []}), encoding="utf-8")

    out_dir = fake_repo / rel_out
    assert (
        hr.main(
            [
                "--manifest",
                str(manifest),
                "--ledger",
                str(ledger),
                "--upstreams-dir",
                str(tmp_path / "no-upstreams"),
                "--out-dir",
                str(out_dir),
            ]
        )
        == 0
    )
    assert list(out_dir.glob("*.md")) and list(out_dir.glob("*.json"))

    status = subprocess.run(
        ["git", "-C", str(fake_repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert status == "", f"harvest output dirtied checkout: {status!r}"

    state_dir = tmp_path / "state"
    rc = lane_runner.run_lane(
        "learning",
        state_dir,
        fake_repo,
        quota=lambda: {"width": 1, "codex_status": "AVAILABLE"},
    )
    assert rc == 0
    record = json.loads((state_dir / "lane.jsonl").read_text(encoding="utf-8"))
    assert record["decision"] == "noop"
