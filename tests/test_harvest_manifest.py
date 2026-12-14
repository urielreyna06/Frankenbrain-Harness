"""Tests for src/harvest_manifest.py -- structured source/harvest manifest
with per-piece provenance (H06/TD06). Every piece records pin/license/base/
local or declares a PROVENANCE GAP; three-way diff is only allowed when the
base is known.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.harvest_manifest import (
    KINDS,
    SCHEMA_VERSION,
    load_manifest,
    main,
    piece_status,
    report,
    validate_manifest,
)


def _piece(
    *,
    piece_id: str = "council",
    kind: str = "skill",
    repo: str | None = "affaan-m/ECC",
    pin: str | None = "v1.10.0",
    license: str | None = "MIT",
    local_path: str | None = "30_Skills/skills/council/SKILL.md",
    base_path: str | None = "skills/council/SKILL.md",
    base_commit: str | None = "d8409a4",
    adopted: str | None = "2026-05-31",
    status: str = "pinned",
    provenance_gap: bool = False,
    gap_reason: str | None = None,
) -> dict:
    return {
        "id": piece_id,
        "kind": kind,
        "source": {"repo": repo, "pin": pin, "license": license},
        "harvest": {
            "local_path": local_path,
            "base_path": base_path,
            "base_commit": base_commit,
            "adopted": adopted,
            "status": status,
        },
        "provenance_gap": provenance_gap,
        "gap_reason": gap_reason,
    }


def _manifest(*pieces: dict) -> dict:
    return {"schema_version": SCHEMA_VERSION, "pieces": list(pieces)}


def _write(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "harvest-manifest.json"
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


class TestValidation:
    def test_loads_valid_manifest(self, tmp_path: Path) -> None:
        path = _write(tmp_path, _manifest(_piece()))
        pieces = load_manifest(path)
        assert len(pieces) == 1
        assert pieces[0].id == "council"
        assert pieces[0].kind == "skill"
        assert pieces[0].source.pin == "v1.10.0"
        assert pieces[0].harvest.local_path == "30_Skills/skills/council/SKILL.md"

    def test_rejects_missing_schema_version(self, tmp_path: Path) -> None:
        path = _write(tmp_path, {"pieces": [_piece()]})
        with pytest.raises(ValueError, match="schema_version"):
            validate_manifest(json.loads(path.read_text(encoding="utf-8")))

    def test_verdict_is_optional_and_validated(self) -> None:
        validate_manifest(_manifest(_piece()))
        validate_manifest(
            _manifest({**_piece(), "verdict": "Adapt", "verdict_source": "x.md"})
        )
        validate_manifest(
            _manifest({**_piece(), "verdict": None, "verdict_note": "sin evidencia"})
        )

    @pytest.mark.parametrize(
        "extra",
        [
            {"verdict": "Maybe", "verdict_source": "x.md"},
            {"verdict": "Skip"},
            {"verdict": None},
        ],
    )
    def test_rejects_bad_verdict(self, extra: dict) -> None:
        with pytest.raises(ValueError, match="verdict"):
            validate_manifest(_manifest({**_piece(), **extra}))

    def test_real_manifest_has_explicit_verdict_on_every_piece(self) -> None:
        from src._vault import DEFAULT_VAULT

        path = DEFAULT_VAULT / "10_Specs" / "arquitectura" / "harvest-manifest.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert all("verdict" in piece for piece in raw["pieces"])
        load_manifest(path)

    def test_rejects_unknown_kind(self, tmp_path: Path) -> None:
        path = _write(tmp_path, _manifest(_piece(kind="widget")))
        with pytest.raises(ValueError, match="kind"):
            validate_manifest(json.loads(path.read_text(encoding="utf-8")))

    def test_rejects_gap_without_reason(self, tmp_path: Path) -> None:
        path = _write(
            tmp_path,
            _manifest(_piece(provenance_gap=True, gap_reason=None)),
        )
        with pytest.raises(ValueError, match="gap_reason"):
            validate_manifest(json.loads(path.read_text(encoding="utf-8")))

    def test_rejects_pinned_without_pin(self, tmp_path: Path) -> None:
        path = _write(tmp_path, _manifest(_piece(pin=None)))
        with pytest.raises(ValueError, match="pin"):
            validate_manifest(json.loads(path.read_text(encoding="utf-8")))

    def test_rejects_pinned_without_local_path(self, tmp_path: Path) -> None:
        path = _write(tmp_path, _manifest(_piece(local_path=None)))
        with pytest.raises(ValueError, match="local_path"):
            validate_manifest(json.loads(path.read_text(encoding="utf-8")))

    def test_gap_may_omit_pin_and_local(self, tmp_path: Path) -> None:
        path = _write(
            tmp_path,
            _manifest(
                _piece(
                    repo=None,
                    pin=None,
                    license=None,
                    local_path=None,
                    base_path=None,
                    base_commit=None,
                    provenance_gap=True,
                    gap_reason="no commit/base path per piece",
                )
            ),
        )
        pieces = validate_manifest(json.loads(path.read_text(encoding="utf-8")))
        assert pieces[0].provenance_gap is True

    def test_pattern_may_omit_pin_and_local(self, tmp_path: Path) -> None:
        path = _write(
            tmp_path,
            _manifest(
                _piece(
                    kind="pattern",
                    repo="atilafassina/xavier",
                    pin=None,
                    local_path=None,
                    base_path=None,
                    base_commit=None,
                )
            ),
        )
        pieces = validate_manifest(json.loads(path.read_text(encoding="utf-8")))
        assert pieces[0].kind == "pattern"
        assert pieces[0].can_three_way_diff is False


class TestThreeWayDiffPolicy:
    def test_allowed_when_base_known(self) -> None:
        piece = validate_manifest(_manifest(_piece()))[0]
        assert piece.can_three_way_diff is True

    def test_denied_for_provenance_gap(self) -> None:
        piece = validate_manifest(
            _manifest(_piece(provenance_gap=True, gap_reason="no base"))
        )[0]
        assert piece.can_three_way_diff is False

    def test_denied_when_base_commit_missing(self) -> None:
        piece = validate_manifest(_manifest(_piece(base_commit=None)))[0]
        assert piece.can_three_way_diff is False

    def test_denied_when_base_path_missing(self) -> None:
        piece = validate_manifest(_manifest(_piece(base_path=None)))[0]
        assert piece.can_three_way_diff is False


class TestStatusAndReport:
    def test_status_classification(self) -> None:
        pinned = validate_manifest(_manifest(_piece()))[0]
        gap = validate_manifest(
            _manifest(_piece(provenance_gap=True, gap_reason="no base"))
        )[0]
        reference = validate_manifest(_manifest(_piece(kind="reference")))[0]
        assert piece_status(pinned) == "PINNED"
        assert piece_status(gap) == "PROVENANCE_GAP"
        assert piece_status(reference) == "NOT_INSTALLED"

    def test_report_counts(self) -> None:
        pieces = validate_manifest(
            _manifest(
                _piece(piece_id="council"),
                _piece(piece_id="code-tour", provenance_gap=True, gap_reason="no base"),
                _piece(piece_id="hermes", kind="reference"),
            )
        )
        r = report(pieces)
        assert r["total"] == 3
        assert r["by_status"]["PINNED"] == 1
        assert r["by_status"]["PROVENANCE_GAP"] == 1
        assert r["by_status"]["NOT_INSTALLED"] == 1
        assert r["three_way_diff_eligible"] == 1


class TestCli:
    def test_check_exits_zero_on_valid_manifest(self, tmp_path: Path, capsys) -> None:
        path = _write(tmp_path, _manifest(_piece()))
        assert main(["--manifest", str(path), "--check"]) == 0
        out = capsys.readouterr().out
        assert "PINNED" in out
        assert "1 piece(s)" in out

    def test_check_exits_nonzero_on_invalid_manifest(self, tmp_path: Path) -> None:
        path = _write(tmp_path, _manifest(_piece(kind="widget")))
        assert main(["--manifest", str(path), "--check"]) == 1

    def test_report_prints_gap_pieces(self, tmp_path: Path, capsys) -> None:
        path = _write(
            tmp_path,
            _manifest(
                _piece(piece_id="council"),
                _piece(
                    piece_id="coder", provenance_gap=True, gap_reason="combined origins"
                ),
            ),
        )
        assert main(["--manifest", str(path)]) == 0
        out = capsys.readouterr().out
        assert "coder" in out
        assert "PROVENANCE_GAP" in out
