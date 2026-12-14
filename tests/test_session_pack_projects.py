"""Per-project ``Latest checkpoint (<project>)`` pointers in the session pack."""

from __future__ import annotations

import os
from pathlib import Path

from src.update_session_pack import build_session_pack, update_session_pack
from src.vault_links import checkpoint_ordering, stale_pointer


def _cp(vault: Path, name: str, mtime: int, frontmatter: str = "") -> None:
    d = vault / "20_Checkpoints"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{name}.md"
    body = f"---\n{frontmatter}\n---\nx\n" if frontmatter else "x\n"
    path.write_text(body, encoding="utf-8")
    os.utime(path, (mtime, mtime))


def _pack(vault: Path, *lines: str) -> None:
    (vault / "00_System").mkdir(parents=True, exist_ok=True)
    (vault / "00_System" / "session-pack.md").write_text(
        "# Pack\n\n" + "\n".join(lines) + "\n", encoding="utf-8"
    )


def _interleaved(vault: Path) -> None:
    _cp(vault, "2026-12-02_fbk-a", 100)
    _cp(vault, "2026-12-02_rumbo-a", 200)
    _cp(vault, "2026-12-03_fbk-b", 300)
    _cp(vault, "2026-12-03_rumbo-b", 400)


def test_old_format_keeps_whole_directory_semantics(tmp_path: Path) -> None:
    _interleaved(tmp_path)
    _pack(tmp_path, "Latest checkpoint: [[2026-12-03_fbk-b]].")
    assert stale_pointer(tmp_path) == ("2026-12-03_fbk-b", ["2026-12-03_rumbo-b"])
    assert checkpoint_ordering(tmp_path).is_stale is True


def test_interleaved_projects_are_not_stale(tmp_path: Path) -> None:
    _interleaved(tmp_path)
    _pack(
        tmp_path,
        "Latest checkpoint (FBK): [[2026-12-03_fbk-b]].",
        "Latest checkpoint (Rumbo): [[2026-12-03_rumbo-b]].",
    )
    ordering = checkpoint_ordering(tmp_path)
    assert ordering.is_stale is False
    assert stale_pointer(tmp_path)[1] == []


def test_only_the_project_with_an_old_pointer_is_stale(tmp_path: Path) -> None:
    _interleaved(tmp_path)
    _pack(
        tmp_path,
        "Latest checkpoint (FBK): [[2026-12-02_fbk-a]].",
        "Latest checkpoint (Rumbo): [[2026-12-03_rumbo-b]].",
    )
    ordering = checkpoint_ordering(tmp_path)
    assert ordering.is_stale is True
    assert ordering.project == "fbk"
    assert ordering.newer == ["2026-12-03_fbk-b"]
    assert stale_pointer(tmp_path) == ("2026-12-02_fbk-a", ["2026-12-03_fbk-b"])


def test_frontmatter_project_beats_name_slug(tmp_path: Path) -> None:
    _cp(tmp_path, "2026-12-02_fbk-a", 100)
    _cp(tmp_path, "2026-12-03_misc", 200, frontmatter="project: rumbo")
    _pack(tmp_path, "Latest checkpoint (FBK): [[2026-12-02_fbk-a]].")
    assert checkpoint_ordering(tmp_path).is_stale is False


def test_unidentifiable_checkpoint_counts_for_default_project(tmp_path: Path) -> None:
    _cp(tmp_path, "2026-12-02_fbk-a", 100)
    _cp(tmp_path, "2026-12-03_cierre-x", 200)
    _pack(tmp_path, "Latest checkpoint (FBK): [[2026-12-02_fbk-a]].")
    assert checkpoint_ordering(tmp_path).newer == ["2026-12-03_cierre-x"]


def _write(vault: Path, name: str, project: str) -> str:
    update_session_pack(
        vault,
        name,
        [],
        [],
        test_count=1,
        checkpoint_title="t",
        project=project,
    )
    return (vault / "00_System" / "session-pack.md").read_text(encoding="utf-8")


def test_update_one_project_leaves_the_other_untouched(tmp_path: Path) -> None:
    _interleaved(tmp_path)
    _write(tmp_path, "2026-12-02_fbk-a", "FBK")
    text = _write(tmp_path, "2026-12-02_rumbo-a", "Rumbo")
    assert "Latest checkpoint (FBK): [[2026-12-02_fbk-a]]." in text
    assert "Latest checkpoint (Rumbo): [[2026-12-02_rumbo-a]]." in text
    # Re-entry follows the default project; Rumbo's update must not move it.
    assert "-> [[2026-12-02_fbk-a]]." in text

    text = _write(tmp_path, "2026-12-03_fbk-b", "fbk")
    assert "Latest checkpoint (FBK): [[2026-12-03_fbk-b]]." in text
    assert "Latest checkpoint (Rumbo): [[2026-12-02_rumbo-a]]." in text
    assert text.count("Latest checkpoint (") == 2
    assert "Re-entry: this pack -> [[project-context]] -> [[2026-12-03_fbk-b]]." in text


def test_build_without_project_is_the_original_form() -> None:
    content = build_session_pack("t", "c", [], [], test_count=1)
    assert content.endswith(
        "- Re-entry: this pack -> [[project-context]] -> [[c]].\n"
        "  Latest checkpoint: [[c]].\n"
    )
