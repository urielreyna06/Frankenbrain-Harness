"""RED tests for the vault staleness guard — `backlog.md` B13 mitigation (3).

**These are expected to FAIL until the guard is implemented.** They are the first
half of a deliberate cross-harness handoff (v0 bar #4): written in Cowork, to be
made green in a fresh Claude Code session resuming from vault state alone.

## The defect they pin

`/checkpoint` regenerates `session-pack.md` from scratch and snapshots the vault.
If another session commits to the vault between the moment this session *read* the
state and the moment it *writes*, the write silently overwrites a newer view. That
happened on 2026-08-05: a Claude Code `/checkpoint` committed a factual claim a
Cowork session had already disproved. Neither was careless; they held different
evidence and one wrote first.

`decision-log` has `Status: Superseded` for decisions. There is no equivalent for
facts, no write-ordering, and no way for a later reader to know a committed
statement was contested. Three mitigations were proposed; two are conventions and
**this is the only mechanical one**, which by P9 makes it the only one that will
hold.

## The contract to implement

`update_session_pack(..., expect_head=<sha>)`:

- `expect_head=None` (default) — current behaviour, unchanged. Every existing
  caller and test must keep passing.
- `expect_head=<sha>` matching the vault's current HEAD — proceed normally.
- `expect_head=<sha>` **not** matching — raise `VaultMovedError` **before writing
  anything**, naming both shas.
- Not a git repo, or HEAD unreadable — proceed, but this is a judgement call:
  the guard exists to prevent a silent overwrite, and refusing to run outside git
  would break `tmp_path` callers that have no repo. Fail *open* here and say so,
  which is the opposite of `checkpoint_guard`'s default and deliberately so:
  there, not knowing means the rule might apply; here, no repo means no concurrent
  writer to collide with.

CLI: `--expect-head <sha>`, plumbed through `main`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.update_session_pack import update_session_pack

# `VaultMovedError` and `main` are imported *inside* the tests, not at module
# level, so this file still collects while the guard is unimplemented. Otherwise
# the RED signal is a single collection error instead of a readable list of
# failing assertions -- and a collection error hides which parts of the contract
# are unmet.


def _vault(tmp_path: Path) -> Path:
    """A minimal vault that is also a git repo with one commit."""
    vault = tmp_path / "vault"
    (vault / "00_System").mkdir(parents=True)
    (vault / "20_Checkpoints").mkdir(parents=True)
    (vault / "20_Checkpoints" / "cp.md").write_text(
        "---\ntitle: A Checkpoint\ntype: checkpoint\n---\n\n# A Checkpoint\n",
        encoding="utf-8",
    )
    (vault / "00_System" / "session-pack.md").write_text(
        "old pack\n\n## Validation\n\n- old\n", encoding="utf-8"
    )
    for args in (
        ["git", "init", "-q", str(vault)],
        ["git", "-C", str(vault), "config", "user.email", "t@t"],
        ["git", "-C", str(vault), "config", "user.name", "t"],
        ["git", "-C", str(vault), "add", "-A"],
        ["git", "-C", str(vault), "commit", "-qm", "initial"],
    ):
        subprocess.run(args, check=True, capture_output=True)
    return vault


def _head(vault: Path) -> str:
    out = subprocess.run(
        ["git", "-C", str(vault), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


def _commit_something(vault: Path, name: str = "other.md") -> None:
    """Simulate a concurrent session committing between read and write."""
    (vault / "00_System" / name).write_text("from another session\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(vault), "add", "-A"], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-C", str(vault), "commit", "-qm", "concurrent"],
        check=True,
        capture_output=True,
    )


def _update(vault: Path, **kw):
    return update_session_pack(
        vault,
        "cp",
        ["- a file"],
        ["1. a question"],
        test_count=437,
        black_files=50,
        **kw,
    )


class TestBackwardCompatible:
    """The guard must be opt-in. Every existing caller passes no expect_head."""

    def test_no_expect_head_behaves_exactly_as_before(self, tmp_path: Path) -> None:
        vault = _vault(tmp_path)
        pack = _update(vault)
        assert pack.read_text(encoding="utf-8").startswith("old pack")
        assert "437 passed" in pack.read_text(encoding="utf-8")

    def test_matching_head_proceeds(self, tmp_path: Path) -> None:
        vault = _vault(tmp_path)
        pack = _update(vault, expect_head=_head(vault))
        assert "437 passed" in pack.read_text(encoding="utf-8")


class TestRefusesToOverwriteANewerVault:
    """The B13 case: another session committed while we were thinking."""

    def test_moved_head_raises(self, tmp_path: Path) -> None:
        vault = _vault(tmp_path)
        observed = _head(vault)
        _commit_something(vault)

        from src.update_session_pack import VaultMovedError

        with pytest.raises(VaultMovedError):
            _update(vault, expect_head=observed)

    def test_the_pack_is_not_written_when_it_refuses(self, tmp_path: Path) -> None:
        """Refusing after writing would be worse than not refusing at all."""
        vault = _vault(tmp_path)
        observed = _head(vault)
        _commit_something(vault)

        from src.update_session_pack import VaultMovedError

        with pytest.raises(VaultMovedError):
            _update(vault, expect_head=observed)
        assert (
            vault / "00_System" / "session-pack.md"
        ).read_text() == "old pack\n\n## Validation\n\n- old\n"

    def test_the_error_names_both_shas(self, tmp_path: Path) -> None:
        """A refusal that does not say what moved is a refusal nobody can act on."""
        vault = _vault(tmp_path)
        observed = _head(vault)
        _commit_something(vault)
        actual = _head(vault)

        from src.update_session_pack import VaultMovedError

        with pytest.raises(VaultMovedError) as exc:
            _update(vault, expect_head=observed)
        message = str(exc.value)
        assert observed[:7] in message and actual[:7] in message


class TestFailsOpenOutsideGit:
    """Deliberately the opposite default from checkpoint_guard.

    There, "cannot tell" means the rule might apply -> deny. Here, no repo means
    there is no concurrent writer to collide with -> proceed. Same reasoning,
    opposite conclusion, and worth stating so the inconsistency is not read as an
    oversight.
    """

    def test_non_repo_vault_still_writes(self, tmp_path: Path) -> None:
        vault = tmp_path / "plain"
        (vault / "00_System").mkdir(parents=True)
        (vault / "20_Checkpoints").mkdir(parents=True)
        (vault / "20_Checkpoints" / "cp.md").write_text(
            "---\ntitle: A Checkpoint\ntype: checkpoint\n---\n", encoding="utf-8"
        )
        pack = _update(vault, expect_head="0" * 40)
        assert "437 passed" in pack.read_text(encoding="utf-8")


class TestCLI:
    def test_expect_head_flag_is_accepted(self, tmp_path: Path, capsys) -> None:
        from src.update_session_pack import main

        vault = _vault(tmp_path)
        main(
            [
                "--vault",
                str(vault),
                "--checkpoint",
                "cp",
                "--test-count",
                "437",
                "--black-files",
                "50",
                "--black-clean",
                "--files-touched",
                "- a file",
                "--open-questions",
                "1. a question",
                "--expect-head",
                _head(vault),
            ]
        )
        assert "437 passed" in (vault / "00_System" / "session-pack.md").read_text(
            encoding="utf-8"
        )

    def test_cli_exits_nonzero_when_the_vault_moved(
        self, tmp_path: Path, capsys
    ) -> None:
        """Must fail for the RIGHT reason.

        While `--expect-head` is an unknown flag, argparse exits non-zero on its
        own — so a bare "exit code != 0" assertion passes before anything is
        implemented. That is a test green for the wrong reason, which is the
        failure mode this project keeps finding. Assert on the *message* too:
        argparse says "unrecognized arguments", the guard must say the vault moved
        and leave the pack untouched.
        """
        from src.update_session_pack import main

        vault = _vault(tmp_path)
        observed = _head(vault)
        _commit_something(vault)
        with pytest.raises(SystemExit) as exc:
            main(
                [
                    "--vault",
                    str(vault),
                    "--checkpoint",
                    "cp",
                    "--test-count",
                    "437",
                    "--black-files",
                    "50",
                    "--black-clean",
                    "--files-touched",
                    "- a file",
                    "--open-questions",
                    "1. a question",
                    "--expect-head",
                    observed,
                ]
            )
        assert exc.value.code != 0
        err = capsys.readouterr().err.lower()
        assert "unrecognized" not in err, "argparse rejected the flag; guard not wired"
        assert observed[:7] in err or "moved" in err or "changed" in err
        assert (
            vault / "00_System" / "session-pack.md"
        ).read_text() == "old pack\n\n## Validation\n\n- old\n"
