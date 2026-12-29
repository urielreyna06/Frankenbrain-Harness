"""update_session_pack only touches its own lines in an existing pack."""

from __future__ import annotations

from pathlib import Path

from src.update_session_pack import update_session_pack

REAL_LIKE = """---
title: Session Pack
type: pack
tags: [system, pack]
---

# Session Pack

Live operating snapshot. Workflow: [[spec-session-pack]]. Overwritten in place.

## Latest verified state (2026-12-02)

- `master` adelantado; roadmap 10/10.
- Rumbo: tags v1.0.0 -> v1.2.5.

## Active Orca automations

- `auto-0001` -- lunes 09:00.

## Open items

- Linea desconocida con [[enlace]].

## State / focus / next

- Re-entry: this pack -> [[project-context]] -> [[fbk-old]].
  Latest checkpoint (FBK): [[fbk-old]].
  Latest checkpoint (Rumbo): [[rumbo-old]].
"""


def _run(vault: Path, name: str, project: str | None) -> str:
    update_session_pack(
        vault,
        name,
        ["a"],
        ["q"],
        test_count=1,
        checkpoint_title="t",
        project=project,
    )
    return (vault / "00_System" / "session-pack.md").read_bytes().decode("utf-8")


def _seed(vault: Path, text: str) -> Path:
    path = vault / "00_System" / "session-pack.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def test_fbk_update_changes_only_its_lines(tmp_path: Path) -> None:
    _seed(tmp_path, REAL_LIKE)
    out = _run(tmp_path, "fbk-new", "fbk")
    expected = REAL_LIKE.replace("[[fbk-old]]", "[[fbk-new]]")
    assert out == expected


def test_rumbo_update_touches_neither_fbk_nor_sections(tmp_path: Path) -> None:
    _seed(tmp_path, REAL_LIKE)
    out = _run(tmp_path, "rumbo-new", "Rumbo")
    assert out == REAL_LIKE.replace("[[rumbo-old]]", "[[rumbo-new]]")


def test_new_project_line_is_appended_after_the_last_pointer(tmp_path: Path) -> None:
    _seed(tmp_path, REAL_LIKE)
    out = _run(tmp_path, "x-1", "Other")
    assert out == REAL_LIKE + "  Latest checkpoint (Other): [[x-1]].\n"


def test_missing_pack_is_created(tmp_path: Path) -> None:
    out = _run(tmp_path, "c1", "fbk")
    assert out.startswith("---\ntitle: Session Pack\n")
    assert "Latest checkpoint (fbk): [[c1]]." in out


def test_old_unlabeled_format_updates_that_line(tmp_path: Path) -> None:
    old = (
        "# Session Pack\n\n## Manual\n\nkeep me\n\n## State / focus / next\n\n"
        "- Re-entry: this pack -> [[project-context]] -> [[a]].\n"
        "  Latest checkpoint: [[a]].\n"
    )
    _seed(tmp_path, old)
    assert _run(tmp_path, "b", None) == old.replace("[[a]]", "[[b]]")


def test_managed_sections_are_refreshed_when_present(tmp_path: Path) -> None:
    old = (
        "# Session Pack\n\n## Files touched (latest block)\n\n- old\n\n"
        "## Manual\n\nkeep me\n\n## Validation\n\n- old\n"
    )
    _seed(tmp_path, old)
    out = _run(tmp_path, "c", None)
    assert "- a\n\n## Manual\n\nkeep me\n\n## Validation\n\n" in out
    assert "- old" not in out
    assert "**1 passed, 0 failures**" in out


def test_idempotent(tmp_path: Path) -> None:
    path = _seed(tmp_path, REAL_LIKE)
    first = _run(tmp_path, "fbk-new", "fbk")
    again = _run(tmp_path, "fbk-new", "fbk")
    assert first == again == path.read_text(encoding="utf-8")


def test_crlf_pack_is_preserved(tmp_path: Path) -> None:
    crlf = REAL_LIKE.replace("\n", "\r\n")
    path = _seed(tmp_path, crlf)
    _run(tmp_path, "fbk-new", "fbk")
    assert path.read_bytes() == crlf.replace("fbk-old", "fbk-new").encode("utf-8")
