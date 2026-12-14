"""Tests for src/vault_links.py."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from src.vault_links import (
    CheckpointOrdering,
    _git_added_dates,
    audit_links,
    audit_vault,
    checkpoint_ordering,
    extract_links,
    find_broken_links,
    main,
    stale_pointer,
)


def test_extract_plain_link():
    assert extract_links("see [[spec-handoff]] now") == ["spec-handoff"]


def test_extract_strips_alias_heading_and_block():
    text = "[[note|Alias]] [[other#Section]] [[third^block]]"
    assert extract_links(text) == ["note", "other", "third"]


def test_extract_deduplicates_preserving_order():
    assert extract_links("[[b]] [[a]] [[b]]") == ["b", "a"]


def test_extract_none_when_no_links():
    assert extract_links("plain text, no links") == []


def test_extract_multiple_links_on_one_line():
    assert extract_links("[[x]] and [[y]]") == ["x", "y"]


def test_extract_ignores_empty_target():
    assert extract_links("[[]] [[ ]] [[real]]") == ["real"]


def test_find_broken_reports_missing_only():
    notes = {"a.md": "[[exists]] and [[missing]]"}
    assert find_broken_links(notes, {"exists"}) == {"a.md": ["missing"]}


def test_find_broken_empty_when_all_exist():
    notes = {"a.md": "[[exists]]"}
    assert find_broken_links(notes, {"exists"}) == {}


def test_find_broken_sorted_targets():
    notes = {"a.md": "[[z]] [[m]] [[a]]"}
    assert find_broken_links(notes, set()) == {"a.md": ["a", "m", "z"]}


def test_audit_links_detects_broken(tmp_path: Path):
    (tmp_path / "real.md").write_text("anchor", encoding="utf-8")
    (tmp_path / "a.md").write_text("[[real]] and [[ghost]]", encoding="utf-8")
    assert audit_links(tmp_path) == {"a.md": ["ghost"]}


def test_audit_links_clean_vault(tmp_path: Path):
    (tmp_path / "real.md").write_text("anchor", encoding="utf-8")
    (tmp_path / "a.md").write_text("[[real]]", encoding="utf-8")
    assert audit_links(tmp_path) == {}


def test_inline_code_span_is_not_a_link():
    """Specs quote wikilink syntax; quoting is not linking."""
    assert extract_links("Audit Obsidian `[[wikilinks]]` here") == []


def test_multi_backtick_span_is_not_a_link():
    assert extract_links("``[[impl-<name>]]``") == []


def test_fenced_block_is_not_a_link():
    text = "before\n```\n- Re-entry: [[checkpoint_name]]\n```\nafter [[real-note]]"
    assert extract_links(text) == ["real-note"]


def test_tilde_fence_is_not_a_link():
    text = "~~~\n[[inside]]\n~~~\n[[outside]]"
    assert extract_links(text) == ["outside"]


def test_link_adjacent_to_code_still_counts():
    """Stripping code must not swallow links that merely sit near it."""
    assert extract_links("`code` then [[note]] then `more`") == ["note"]


def test_dot_directory_notes_are_not_audited(tmp_path: Path):
    """Third-party config dirs are link targets, never audit sources."""
    (tmp_path / ".claudian").mkdir()
    (tmp_path / ".claudian" / "system.md").write_text("[[folder/note.md]]")
    (tmp_path / "real.md").write_text("[[nowhere]]")
    broken = audit_links(tmp_path)
    assert broken == {"real.md": ["nowhere"]}


def test_dot_directory_notes_still_resolve_as_targets(tmp_path: Path):
    (tmp_path / ".obsidian").mkdir()
    (tmp_path / ".obsidian" / "config-note.md").write_text("x")
    (tmp_path / "real.md").write_text("see [[config-note]]")
    assert audit_links(tmp_path) == {}


class TestStalePointer:
    """B14: the failure that disagrees with nothing.

    ``session-pack.md``'s ``Latest checkpoint:`` line is what the whole re-entry
    chain hangs off. On 2026-08-05 it was one note behind, so the documented path
    did not reach the active task -- and *no existing check could see it*. The
    pointer resolved to a real note, so link auditing passed; it contradicted no
    command output, so P10 never fired. Internally consistent and silently wrong.
    """

    def _vault(self, tmp_path: Path, pointer: str, checkpoints: list[str]) -> Path:
        (tmp_path / "00_System").mkdir(parents=True, exist_ok=True)
        (tmp_path / "20_Checkpoints").mkdir(parents=True, exist_ok=True)
        (tmp_path / "00_System" / "session-pack.md").write_text(
            f"# Session Pack\n\n- Latest checkpoint: [[{pointer}]].\n", encoding="utf-8"
        )
        for name in checkpoints:
            (tmp_path / "20_Checkpoints" / f"{name}.md").write_text(
                "x", encoding="utf-8"
            )
        return tmp_path

    def test_detects_a_pointer_left_behind(self, tmp_path: Path) -> None:
        v = self._vault(
            tmp_path, "2026-08-05-first", ["2026-08-05-first", "2026-08-06-second"]
        )
        pointed, newer = stale_pointer(v)
        assert pointed == "2026-08-05-first"
        assert newer == ["2026-08-06-second"]

    def test_current_pointer_is_silent(self, tmp_path: Path) -> None:
        v = self._vault(
            tmp_path, "2026-08-06-second", ["2026-08-05-first", "2026-08-06-second"]
        )
        assert stale_pointer(v)[1] == []

    def test_returns_every_later_note_not_just_one(self, tmp_path: Path) -> None:
        """The list is the point: the reader judges the ordering, not a verdict."""
        v = self._vault(
            tmp_path, "2026-08-05a", ["2026-08-05a", "2026-08-05b", "2026-08-05c"]
        )
        assert stale_pointer(v)[1] == ["2026-08-05b", "2026-08-05c"]

    def test_missing_pack_is_not_staleness(self, tmp_path: Path) -> None:
        (tmp_path / "20_Checkpoints").mkdir(parents=True)
        assert stale_pointer(tmp_path) == (None, [])

    def test_missing_checkpoints_dir_is_not_staleness(self, tmp_path: Path) -> None:
        (tmp_path / "00_System").mkdir(parents=True)
        (tmp_path / "00_System" / "session-pack.md").write_text("no pointer here")
        assert stale_pointer(tmp_path) == (None, [])

    def test_pack_without_a_pointer_line_is_not_staleness(self, tmp_path: Path) -> None:
        """Absence of a pointer is absence, not a stale pointer."""
        v = self._vault(tmp_path, "x", ["2026-08-05-only"])
        (v / "00_System" / "session-pack.md").write_text("# Pack\n\nno pointer\n")
        assert stale_pointer(v) == (None, [])


class TestStalePointerIsReportedByTheAudit:
    """Built is not running. The function existing protects nothing."""

    def _stale(self, tmp_path: Path) -> Path:
        (tmp_path / "00_System").mkdir(parents=True)
        (tmp_path / "20_Checkpoints").mkdir(parents=True)
        (tmp_path / "00_System" / "session-pack.md").write_text(
            "- Latest checkpoint: [[2026-08-05-old]].\n", encoding="utf-8"
        )
        import os

        for index, n in enumerate(("2026-08-05-old", "2026-08-06-new")):
            checkpoint = tmp_path / "20_Checkpoints" / f"{n}.md"
            checkpoint.write_text("x", encoding="utf-8")
            timestamp = 1_750_000_000 + index * 60
            os.utime(checkpoint, (timestamp, timestamp))
        return tmp_path

    def test_cli_names_the_newer_note(self, tmp_path: Path, capsys) -> None:
        import pytest

        with pytest.raises(SystemExit):
            main(["--vault", str(self._stale(tmp_path))])
        err = capsys.readouterr().err
        assert "2026-08-06-new" in err
        assert "2026-08-05-old" in err

    def test_a_stale_pointer_fails_the_audit(self, tmp_path: Path, capsys) -> None:
        """Exit 1, same as a broken link.

        Decision recorded 2026-08-05: exit codes answer *did it pass*; the message
        answers *what is wrong*. Both conditions are failures of the same audit, and
        the output distinguishes them unambiguously -- so a separate code would add
        a branch for callers to get wrong without adding information.
        """
        import pytest

        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(self._stale(tmp_path))])
        assert exc.value.code == 1

    def test_a_current_pointer_does_not_fail_the_audit(self, tmp_path: Path) -> None:
        import pytest

        (tmp_path / "00_System").mkdir(parents=True)
        (tmp_path / "20_Checkpoints").mkdir(parents=True)
        (tmp_path / "00_System" / "session-pack.md").write_text(
            "- Latest checkpoint: [[2026-08-06-new]].\n", encoding="utf-8"
        )
        (tmp_path / "20_Checkpoints" / "2026-08-06-new.md").write_text("x")
        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(tmp_path)])
        assert exc.value.code == 0


class TestCliUsesEvidenceNotFilenameOrder:
    """The audit verdict must come from checkpoint_ordering, not stale_pointer.

    B19 sorts after B15 by name, but git records B15 added later. The pointer
    correctly names B15 (the true latest); filename-only ordering would flag
    B19 as newer and fail the audit on a pointer that is not stale.
    """

    def test_same_day_name_inversion_is_not_a_false_positive(
        self, tmp_path: Path, capsys
    ) -> None:
        vault = tmp_path / "vault"
        vault.mkdir()
        _init_git(vault)
        _checkpoint(vault, "2026-09-12_b19-monorepo-plugin-completo")
        _commit_at(vault, "b19 first", "2026-09-12T16:00:00-05:00")
        _checkpoint(vault, "2026-09-12_b15-inventario-claude")
        _commit_at(vault, "b15 later", "2026-09-12T18:00:00-05:00")
        _pack(vault, "2026-09-12_b15-inventario-claude")

        import pytest

        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(vault)])
        assert exc.value.code == 0

    def test_git_confirmed_stale_pointer_still_fails_the_audit(
        self, tmp_path: Path, capsys
    ) -> None:
        """The real B14 shape must still fail: a genuinely older pointer."""
        vault = tmp_path / "vault"
        vault.mkdir()
        _init_git(vault)
        _checkpoint(vault, "2026-08-05-old")
        _commit_at(vault, "old", "2026-08-05T10:00:00-05:00")
        _checkpoint(vault, "2026-08-06-new")
        _commit_at(vault, "new", "2026-08-06T10:00:00-05:00")
        _pack(vault, "2026-08-05-old")

        import pytest

        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(vault)])
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "git" in err and "high" in err

    def test_unverifiable_tie_does_not_fail_the_audit(
        self, tmp_path: Path, capsys
    ) -> None:
        """A tie is unknown, not stale -- inventing an order would reproduce
        the false positive this check exists to catch."""
        vault = tmp_path / "vault"
        vault.mkdir()
        _pack(vault, "a")
        path_a = _checkpoint(vault, "a")
        path_b = _checkpoint(vault, "b")
        tied = time.time()
        os.utime(path_a, (tied, tied))
        os.utime(path_b, (tied, tied))

        import pytest

        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(vault)])
        assert exc.value.code == 0
        assert "UNVERIFIABLE" in capsys.readouterr().err


class TestCoverageIsReported:
    """A zero must be able to fail loudly, or it is not a measurement.

    Before 2026-08-05 this module printed ``0 broken link(s) in 0 note(s).`` and
    exited 0 whether pointed at the real vault or at a path that does not exist.
    The verify step that read "expect 0 broken" was therefore checking nothing.
    """

    def test_audit_vault_reports_how_much_it_read(self, tmp_path: Path):
        (tmp_path / "a.md").write_text("[[b]]")
        (tmp_path / "b.md").write_text("no links")
        result = audit_vault(tmp_path)
        assert result.broken == {}
        assert result.notes_audited == 2
        assert result.notes_loaded == 2

    def test_dot_dir_notes_are_loaded_but_not_audited(self, tmp_path: Path):
        (tmp_path / ".obsidian").mkdir()
        (tmp_path / ".obsidian" / "cfg.md").write_text("x")
        (tmp_path / "real.md").write_text("y")
        result = audit_vault(tmp_path)
        assert (result.notes_audited, result.notes_loaded) == (1, 2)

    def test_empty_vault_reports_zero_audited(self, tmp_path: Path):
        assert audit_vault(tmp_path).notes_audited == 0

    def test_missing_vault_exits_2_not_0(self, tmp_path: Path, capsys):
        """The exact regression: a nonexistent path used to look like a clean pass."""
        import pytest

        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(tmp_path / "does-not-exist")])
        assert exc.value.code == 2
        assert "not a pass" in capsys.readouterr().err

    def test_clean_vault_still_exits_0_and_states_coverage(
        self, tmp_path: Path, capsys
    ):
        (tmp_path / "a.md").write_text("no links here")
        import pytest

        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(tmp_path)])
        assert exc.value.code == 0
        assert "Audited 1 note(s)" in capsys.readouterr().err

    def test_broken_links_still_exit_1(self, tmp_path: Path):
        (tmp_path / "a.md").write_text("[[nowhere]]")
        import pytest

        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(tmp_path)])
        assert exc.value.code == 1


def _git(
    vault: Path, *args: str, env: dict | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(vault), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def _init_git(vault: Path) -> None:
    subprocess.run(["git", "init", "-q", str(vault)], check=True, capture_output=True)
    _git(vault, "config", "user.email", "t@t")
    _git(vault, "config", "user.name", "t")


def _commit_at(vault: Path, message: str, iso_ts: str) -> None:
    """Stage everything and commit it with author/committer date fixed."""
    env = {**os.environ, "GIT_AUTHOR_DATE": iso_ts, "GIT_COMMITTER_DATE": iso_ts}
    _git(vault, "add", "-A", env=env)
    _git(vault, "commit", "-qm", message, env=env)


def _pack(vault: Path, pointer: str) -> None:
    (vault / "00_System").mkdir(parents=True, exist_ok=True)
    (vault / "00_System" / "session-pack.md").write_text(
        f"# Pack\n\n- Latest checkpoint: [[{pointer}]].\n", encoding="utf-8"
    )


def _checkpoint(vault: Path, name: str) -> Path:
    (vault / "20_Checkpoints").mkdir(parents=True, exist_ok=True)
    path = vault / "20_Checkpoints" / f"{name}.md"
    path.write_text("x", encoding="utf-8")
    return path


class TestCheckpointOrdering:
    """The layered, confidence-graded replacement for filename-only ordering.

    Approved scope (2026-08-15, Ronda 13): git creation timestamp (high
    confidence) -> mtime fallback (low) -> lexicographic fallback (low).
    ``stale_pointer()`` itself is untouched -- this is a new sibling
    function, not a rewrite, so its existing callers/tests keep working
    (see ``test_legacy_stale_pointer_is_unchanged`` below).
    """

    def test_absence_of_pointer_is_not_staleness(self, tmp_path: Path) -> None:
        (tmp_path / "20_Checkpoints").mkdir(parents=True)
        result = checkpoint_ordering(tmp_path)
        assert result.pointed is None
        assert result.is_stale is None
        assert result.newer == []

    def test_no_other_checkpoints_is_not_stale(self, tmp_path: Path) -> None:
        _pack(tmp_path, "only-one")
        _checkpoint(tmp_path, "only-one")
        result = checkpoint_ordering(tmp_path)
        assert result.is_stale is False
        assert result.newer == []

    def test_other_projects_checkpoint_does_not_stale_the_pack(
        self, tmp_path: Path
    ) -> None:
        """2026-10-16: a Tópicos II checkpoint flagged frankenbrain's pack as
        stale. A checkpoint declaring another ``project:`` is out of its chain."""
        _pack(tmp_path, "2026-10-15-own")
        _checkpoint(tmp_path, "2026-10-15-own")
        other = _checkpoint(tmp_path, "2026-10-16-other")
        other.write_text("---\ntitle: x\nproject: topicos2\n---\n", encoding="utf-8")
        assert checkpoint_ordering(tmp_path).newer == []
        assert stale_pointer(tmp_path) == ("2026-10-15-own", [])

    def test_checkpoint_naming_this_brain_still_counts(self, tmp_path: Path) -> None:
        _pack(tmp_path, "2026-10-15-own")
        _checkpoint(tmp_path, "2026-10-15-own")
        later = _checkpoint(tmp_path, "2026-10-16-later")
        later.write_text("---\nproject: frankenbrain\n---\n", encoding="utf-8")
        _checkpoint(tmp_path, "2026-10-17-untagged")
        assert stale_pointer(tmp_path) == (
            "2026-10-15-own",
            ["2026-10-16-later", "2026-10-17-untagged"],
        )

    def test_git_confirmed_genuinely_stale_pointer_is_high_confidence(
        self, tmp_path: Path
    ) -> None:
        """The real B14 shape: a truly older pointer, proven by git. Must
        still resolve to ERROR-worthy evidence after this change."""
        vault = tmp_path / "vault"
        vault.mkdir()
        _init_git(vault)
        _checkpoint(vault, "2026-08-05-old")
        _pack(vault, "2026-08-05-old")
        _commit_at(vault, "old checkpoint", "2026-08-05T10:00:00-05:00")
        _checkpoint(vault, "2026-08-06-new")
        _commit_at(vault, "new checkpoint", "2026-08-06T10:00:00-05:00")

        result = checkpoint_ordering(vault)

        assert result.is_stale is True
        assert result.ordering_source == "git"
        assert result.confidence == "high"
        assert result.newer == ["2026-08-06-new"]

    def test_synthetic_alphabetical_inversion_is_not_a_false_positive(
        self, tmp_path: Path
    ) -> None:
        """Reproduces the real 2026-08-15 incident: same-day slugs whose
        alphabetical order is the *reverse* of their real (git) creation
        order. The pointer correctly names the true-latest one -- git
        evidence must say "not stale", not let the name comparison win.

        Under the old (untouched) ``stale_pointer()``, this exact pair
        misreports ``graph-refresh-pre-batch`` as newer, because
        "refresh" > "freshness" lexically even though it was committed
        five hours earlier.
        """
        vault = tmp_path / "vault"
        vault.mkdir()
        _init_git(vault)
        _checkpoint(vault, "2026-08-15_graph-freshness-gate-implemented")
        _commit_at(
            vault,
            "true latest, alphabetically first",
            "2026-08-15T18:28:00-05:00",
        )
        _checkpoint(vault, "2026-08-15_graph-refresh-pre-batch")
        _commit_at(
            vault,
            "true older, alphabetically last",
            "2026-08-15T13:37:00-05:00",
        )
        _pack(vault, "2026-08-15_graph-freshness-gate-implemented")

        result = checkpoint_ordering(vault)

        assert result.is_stale is False
        assert result.newer == []

    def test_uncommitted_checkpoint_falls_back_to_mtime_low_confidence(
        self, tmp_path: Path
    ) -> None:
        vault = tmp_path / "vault"
        vault.mkdir()
        _init_git(vault)
        _checkpoint(vault, "committed-old")
        _pack(vault, "committed-old")
        _commit_at(vault, "old", "2026-08-05T10:00:00-05:00")

        # Written but never committed -- the exact window between
        # new_checkpoint and vault_git_snapshot in a real session.
        _checkpoint(vault, "uncommitted-new")

        result = checkpoint_ordering(vault)

        assert result.is_stale is True
        assert result.ordering_source == "mtime"
        assert result.confidence == "low"
        assert result.newer == ["uncommitted-new"]

    def test_no_git_repo_falls_back_without_raising(self, tmp_path: Path) -> None:
        _pack(tmp_path, "first")
        first = _checkpoint(tmp_path, "first")
        second = _checkpoint(tmp_path, "second")
        # Explicit mtimes: coarse filesystem timestamps (Windows CI) can tie.
        now = time.time()
        os.utime(first, (now - 10, now - 10))
        os.utime(second, (now, now))

        result = checkpoint_ordering(tmp_path)

        assert result.is_stale is True
        assert result.ordering_source in ("mtime", "lexicographic")
        assert result.confidence == "low"

    def test_tied_evidence_is_unverifiable_not_an_arbitrary_winner(
        self, tmp_path: Path
    ) -> None:
        _pack(tmp_path, "a")
        path_a = _checkpoint(tmp_path, "a")
        path_b = _checkpoint(tmp_path, "b")
        tied = time.time()
        os.utime(path_a, (tied, tied))
        os.utime(path_b, (tied, tied))

        result = checkpoint_ordering(tmp_path)

        assert result.is_stale is None
        assert result.ordering_source == "unverifiable"
        assert result.confidence == "none"
        assert result.newer == []

    def test_checker_never_writes_markdown(self, tmp_path: Path) -> None:
        vault = tmp_path / "vault"
        vault.mkdir()
        _init_git(vault)
        _checkpoint(vault, "old")
        _pack(vault, "old")
        _commit_at(vault, "old", "2026-08-05T10:00:00-05:00")
        _checkpoint(vault, "new")
        _commit_at(vault, "new", "2026-08-06T10:00:00-05:00")
        pack_path = vault / "00_System" / "session-pack.md"
        before = pack_path.read_text(encoding="utf-8")

        checkpoint_ordering(vault)

        assert pack_path.read_text(encoding="utf-8") == before

    def test_returns_a_frozen_dataclass(self, tmp_path: Path) -> None:
        result = checkpoint_ordering(tmp_path)
        assert isinstance(result, CheckpointOrdering)

    def test_legacy_stale_pointer_is_unchanged(self, tmp_path: Path) -> None:
        """checkpoint_ordering is a new sibling, not a replacement --
        stale_pointer()'s own lexicographic-only contract must stay
        exactly as it was (B14 regression tests above already cover it;
        this pins the specific real-incident pair as a named example)."""
        v = tmp_path
        (v / "00_System").mkdir(parents=True)
        (v / "20_Checkpoints").mkdir(parents=True)
        (v / "00_System" / "session-pack.md").write_text(
            "- Latest checkpoint: [[2026-08-05-first]].\n", encoding="utf-8"
        )
        for name in ("2026-08-05-first", "2026-08-06-second"):
            (v / "20_Checkpoints" / f"{name}.md").write_text("x")
        assert stale_pointer(v) == ("2026-08-05-first", ["2026-08-06-second"])


class TestGitEvidenceIsBatched:
    """One git subprocess answers every checkpoint, not one per checkpoint.

    The real vault has 82 checkpoints; a per-path ``git log`` would spawn 82
    processes per consumer. The batched call must stay a single subprocess and
    still resolve each checkpoint's first-add date.
    """

    def test_git_added_dates_resolves_every_path_in_one_call(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        vault = tmp_path / "vault"
        vault.mkdir()
        _init_git(vault)
        _checkpoint(vault, "2026-08-05-old")
        _commit_at(vault, "old", "2026-08-05T10:00:00-05:00")
        _checkpoint(vault, "2026-08-06-new")
        _commit_at(vault, "new", "2026-08-06T10:00:00-05:00")

        calls: list[list[str]] = []
        real_run = subprocess.run

        def spy(*args, **kwargs):
            calls.append(args[0])
            return real_run(*args, **kwargs)

        monkeypatch.setattr(subprocess, "run", spy)

        dates = _git_added_dates(vault, "20_Checkpoints")

        assert len(calls) == 1
        assert dates["20_Checkpoints/2026-08-05-old.md"].isoformat() == (
            "2026-08-05T10:00:00-05:00"
        )
        assert dates["20_Checkpoints/2026-08-06-new.md"].isoformat() == (
            "2026-08-06T10:00:00-05:00"
        )

    def test_checkpoint_ordering_makes_one_git_call(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        vault = tmp_path / "vault"
        vault.mkdir()
        _init_git(vault)
        _checkpoint(vault, "old")
        _pack(vault, "old")
        _commit_at(vault, "old", "2026-08-05T10:00:00-05:00")
        _checkpoint(vault, "new")
        _commit_at(vault, "new", "2026-08-06T10:00:00-05:00")

        calls: list[list[str]] = []
        real_run = subprocess.run

        def spy(*args, **kwargs):
            calls.append(args[0])
            return real_run(*args, **kwargs)

        monkeypatch.setattr(subprocess, "run", spy)

        result = checkpoint_ordering(vault)

        git_calls = [c for c in calls if c[0] == "git"]
        assert len(git_calls) == 1
        assert result.is_stale is True
        assert result.newer == ["new"]
