"""Shared vault primitives: path safety, the write guard, the single writer.

This module sits at the bottom of the dependency graph: its only ``src/``
imports are :mod:`src.vault_lock` (which imports only :mod:`src.file_lock`)
and :mod:`src.workspace` (which also imports nothing from ``src/``). So every
bridge can still reuse the guard without a cycle. The Phase 0.1 write
protocol (``expect_head``, dirty-target refusal, atomic replace) lives here
rather than in one bridge, because a rule that lives in one caller protects one
caller. Since U-LOCK-01 the whole check-then-write sequence also runs under a
cross-process writer lock; see :mod:`src.vault_lock` for why flock and not a
PID file.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from src.vault_lock import DEFAULT_TIMEOUT_SECONDS as DEFAULT_LOCK_TIMEOUT
from src.vault_lock import LockTimeout, writer_lock  # noqa: F401 -- re-exported
from src.workspace import resolve_default_vault

DEFAULT_VAULT, DEFAULT_VAULT_SOURCE = resolve_default_vault()

#: Seconds any git subprocess may take before we treat the answer as unknown.
_GIT_TIMEOUT = 5

#: Matched as a whole path segment, never as a substring, so a sibling
#: directory named ``20_Checkpoints_archive`` is not caught by accident.
GUARDED_SEGMENT = "20_Checkpoints"

#: Root-level plugin directories are not note-writing destinations.
DENIED_WRITE_FAMILIES = frozenset(
    {
        ".obsidian",
        ".claude",
        ".claudian",
        ".copilot",
        ".opencode",
        ".smart-env",
        "claude_sessions",
        ".frankenbrain",
    }
)


def is_guarded_path(file_path: object) -> bool:
    """True when *file_path* lies inside a ``20_Checkpoints`` directory.

    Segment equality, not ``in``: mount-independent by construction, and
    immune to a directory that merely starts with the same characters. Moved
    here from ``checkpoint_guard`` (B8) so the single writer can apply the
    same rule that used to live only in a Claude Code hook.
    """
    if not isinstance(file_path, str) or not file_path.strip():
        return False
    parts = Path(file_path.replace("\\", "/")).parts
    return GUARDED_SEGMENT in parts[:-1]


def is_committed_history(file_path: str) -> bool:
    """True when git tracks *file_path* -- i.e. it is in the audit trail.

    Exit codes: ``0`` tracked, ``1`` untracked-but-inside-a-repo, ``128`` not
    a repository at all. Anything other than a clean ``0``/``1`` is treated as
    history and therefore denied -- if the vault is not under git, this
    cannot tell a draft from a record, and the safe reading of "cannot tell"
    is the restrictive one. Deliberately the opposite default from
    :func:`current_head`/:func:`file_has_uncommitted_changes`, which fail
    *open*: those exist so a concurrent writer has someone to collide with,
    and outside git there is none; this one protects committed history, and
    outside git it cannot rule that out.
    """
    path = Path(file_path)
    try:
        completed = subprocess.run(
            ["git", "-C", str(path.parent), "ls-files", "--error-unmatch", path.name],
            capture_output=True,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    if completed.returncode == 0:
        return True
    if completed.returncode == 1:
        return False
    return True


def _rejection_message(
    reason: str, expected_head: str, actual_head: str, path: str | None
) -> str:
    """Render the operator-facing sentence for a refused write.

    Reason-specific on purpose. The first version rendered the "vault moved"
    sentence for *every* rejection, so a dirty target printed the same SHA
    twice as though it were a mismatch -- observed 2026-08-10 against the real
    vault. That sends an operator hunting for a concurrent commit that does not
    exist. The structured ``reason`` was right the whole time; only the prose
    lied, which is the harder failure to notice.
    """
    target = path or "the target file"
    if reason == "target_has_uncommitted_changes":
        return (
            f"{target} has uncommitted local changes at HEAD {actual_head}. "
            "Refusing to overwrite them. Commit or discard them, then retry."
        )
    if reason == "checkpoint_immutable":
        return (
            f"{target} is a committed checkpoint -- an append-only record of "
            "what was believed at the time. Rewriting it destroys that "
            "evidence. Supersede it with a new checkpoint instead."
        )
    return (
        f"Vault moved since read: expected HEAD {expected_head}, "
        f"actual HEAD {actual_head}. Re-read and regenerate the proposal."
    )


class VaultMovedError(Exception):
    """The write was refused: the vault is not in the state it was read in.

    Raised when ``expect_head`` differs from the vault's current HEAD
    (``backlog.md`` B13), or when the target file has uncommitted local
    changes. Carries both SHAs, the path, a machine-readable ``reason`` and
    flags, so callers and telemetry can act without parsing prose.
    """

    def __init__(
        self,
        expected_head: str,
        actual_head: str,
        *,
        reason: str = "stale_vault_revision",
        retryable: bool = True,
        requires_human_review: bool = False,
        path: str | None = None,
    ) -> None:
        self.expected_head = expected_head
        self.actual_head = actual_head
        self.reason = reason
        self.retryable = retryable
        self.requires_human_review = requires_human_review
        self.path = path
        super().__init__(_rejection_message(reason, expected_head, actual_head, path))


def current_head(vault: Path) -> str | None:
    """Return the vault's current HEAD, or ``None`` when unreadable.

    ``None`` covers not-a-repository, unborn HEAD, and git being unavailable.
    Callers treat that as *fail open*: outside git there is no concurrent
    writer to collide with (deliberately the opposite of ``checkpoint_guard``,
    which fails closed -- there, "cannot tell" means the rule may apply).
    """
    try:
        completed = subprocess.run(
            ["git", "-C", str(vault), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def file_has_uncommitted_changes(vault: Path, relative_path: str) -> bool:
    """True when *relative_path* is tracked by git and modified locally.

    Untracked is deliberately **not** dirty. ``git status --porcelain`` prints
    ``?? path`` for a file git has never seen, and counting that as
    "uncommitted changes" would refuse to create any new note and refuse to
    revise any draft. The rule is ``checkpoint_guard``'s: tracked means the
    file is in the audit trail and a local edit there is somebody's unsaved
    work; untracked means it is still a draft.

    ``False`` also covers not-a-repository and git being unavailable, matching
    the fail-open default of :func:`current_head`.
    """
    try:
        completed = subprocess.run(
            ["git", "-C", str(vault), "status", "--porcelain", "--", relative_path],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if completed.returncode != 0:
        return False
    return any(
        line.strip() and not line.startswith("??")
        for line in completed.stdout.splitlines()
    )


def _default_file_mode() -> int:
    """The mode a plain ``write_text`` would produce, given the current umask."""
    current = os.umask(0)
    os.umask(current)
    return 0o666 & ~current


def atomic_write_text(path: Path, content: str) -> None:
    """Write *content* to *path* atomically, preserving the file mode.

    Writes to a temp file in the same directory, then swaps it in with
    ``os.replace``. Same-filesystem temp guarantees the replace is atomic.

    The chmod is not decoration: ``mkstemp`` creates 0600 while ``write_text``
    yields 0644, so an atomic write that skipped it would quietly turn every
    note owner-only. Measured 2026-08-10; invisible on a drvfs mount that
    forces 0777, which is exactly why it needed a test rather than a look.

    Guarantees:
        - If writing the temp file fails, the original file is untouched.
        - If the replace fails, the original file keeps its previous state.
        - The exception is propagated; the caller decides how to handle it.

    Limits:
        - Filesystem-level atomicity only; no cross-process lock. The window
          between a HEAD check and this replace is still open (U-LOCK-01).
    """
    mode = path.stat().st_mode & 0o777 if path.exists() else _default_file_mode()
    fd, temp_path = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(temp_path, mode)
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def resolve_note(vault: Path, relative_path: str) -> Path:
    """Return the absolute note path, raising ValueError on path escape.

    A missing *vault* is reported as a missing vault. Every read and write
    funnels through here, and before this a wrong vault surfaced downstream as
    ``Note not found: <vault>/<note>`` -- blaming the note for the vault's
    problem and sending the reader after the wrong thing. Same lesson as
    :func:`_rejection_message`: a check can be right while its prose lies.
    """
    resolved_vault = vault.resolve()
    if not resolved_vault.is_dir():
        raise NotADirectoryError(
            f"Vault not found: {resolved_vault}. The note may be fine -- the "
            "vault path is not. Check --vault or VAULT_ROOT, or run "
            "`python -m src.status` for the full picture."
        )
    resolved_note = (resolved_vault / relative_path).resolve()
    if not resolved_note.is_relative_to(resolved_vault):
        raise ValueError(
            f"Path escape detected: '{relative_path}' resolves outside the vault."
        )
    return resolved_note


def _record_rejection(
    log_path: Path | None,
    *,
    path: str,
    reason: str,
    expected_head: str | None,
    actual_head: str | None,
    retryable: bool,
    requires_human_review: bool,
) -> None:
    """Emit a rejection event, if a log was given.

    Imported lazily: telemetry is an optional concern for a module every
    bridge depends on, and a write must not fail because logging did. A
    broken log is a reporting problem, not a reason to lose the refusal --
    the exception propagates either way.
    """
    if log_path is None:
        return
    try:
        from src.telemetry import emit_vault_write_rejected

        emit_vault_write_rejected(
            log_path,
            path=path,
            reason=reason,
            expected_head=expected_head,
            actual_head=actual_head,
            retryable=retryable,
            requires_human_review=requires_human_review,
        )
    except Exception:  # noqa: BLE001 -- see docstring
        pass


def write_note_file(
    vault: Path,
    relative_path: str,
    content: str,
    force: bool = False,
    *,
    expect_head: str | None = None,
    lock_timeout: float = DEFAULT_LOCK_TIMEOUT,
    telemetry_log: Path | None = None,
) -> Path:
    """Write *content* to *relative_path* inside *vault*. Return the path written.

    The single note-writing implementation (U-WRITE-01), now carrying the
    Phase 0.1 write guard (U-WRITE-02). Path safety, no-clobber, concurrency
    and atomicity live here so every entry point inherits them, rather than
    each caller carrying its own copy -- two copies is two places to harden.

    Creates parent directories as needed.

    *expect_head* is opt-in. Passing ``None`` (the default, and every caller
    before U-WRITE-02) skips the concurrency checks entirely and behaves
    exactly as before. Passing a SHA asserts "this content was composed
    against that revision":

    - vault HEAD has moved since -> ``VaultMovedError`` (retryable: re-read
      and regenerate the proposal against the new state)
    - target is tracked and locally modified -> ``VaultMovedError`` flagged
      ``requires_human_review`` (not retryable: somebody's unsaved edit is
      there, and no automatic merge is attempted in this phase)

    Both are checked *before* anything is written.

    Since U-LOCK-01 the checks and the replace share one critical section,
    held under the cross-process writer lock for at most *lock_timeout*
    seconds. Before that, the checks answered a question another process could
    invalidate before the replace acted on the answer. The lock is always
    taken: unlike *expect_head* it is not opt-in, because a caller that does
    not know about concurrency is exactly the one that needs protecting.

    *telemetry_log* is opt-in. When given, a refusal is recorded as a
    ``vault_write_rejected`` event before it propagates -- a writer losing
    races silently is indistinguishable from one that is not writing at all.

    Raises:
        LockTimeout: another process held the writer lock past *lock_timeout*.
        ValueError: the path escapes the vault boundary or targets a plugin directory.
        FileExistsError: the note already exists and *force* is False.
        VaultMovedError: the vault is not in the state *expect_head* names.
    """
    note_path = resolve_note(vault, relative_path)
    relative_parts = note_path.relative_to(vault.resolve()).parts
    if relative_parts and relative_parts[0].casefold() in DENIED_WRITE_FAMILIES:
        raise ValueError(
            f"Writing to plugin directory '{relative_parts[0]}' is not allowed: "
            f"'{relative_path}'."
        )
    if (
        len(relative_parts) >= 2
        and relative_parts[0].casefold() == "copilot"
        and relative_parts[1].casefold() == "skills"
    ):
        raise ValueError(
            f"Writing to plugin directory 'copilot/skills' is not allowed: "
            f"'{relative_path}'."
        )

    # Everything from here to the replace runs under the writer lock. Checking
    # HEAD outside it would answer a question about a state that another
    # process can change before we act on the answer (U-LOCK-01).
    try:
        with writer_lock(vault, timeout=lock_timeout):
            head = current_head(vault)
            if (
                head is not None
                and is_guarded_path(str(note_path))
                and is_committed_history(str(note_path))
            ):
                raise VaultMovedError(
                    expected_head=head,
                    actual_head=head,
                    reason="checkpoint_immutable",
                    retryable=False,
                    requires_human_review=True,
                    path=relative_path,
                )

            if expect_head is not None:
                actual_head = current_head(vault)
                if actual_head is not None and actual_head != expect_head:
                    raise VaultMovedError(
                        expected_head=expect_head,
                        actual_head=actual_head,
                        path=relative_path,
                    )
                if file_has_uncommitted_changes(vault, relative_path):
                    raise VaultMovedError(
                        expected_head=actual_head or "unknown",
                        actual_head=actual_head or "unknown",
                        reason="target_has_uncommitted_changes",
                        retryable=False,
                        requires_human_review=True,
                        path=relative_path,
                    )

            if note_path.exists() and not force:
                raise FileExistsError(
                    f"Note already exists: {note_path}. Use --force to overwrite."
                )
            note_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(note_path, content)

    except LockTimeout:
        # A writer that loses races silently is indistinguishable from one
        # that is not writing at all, so the refusal is recorded before it
        # propagates (B13).
        _record_rejection(
            telemetry_log,
            path=relative_path,
            reason="writer_lock_timeout",
            expected_head=None,
            actual_head=None,
            retryable=True,
            requires_human_review=False,
        )
        raise

    return note_path


def load_notes(vault: Path, folder: str | None = None) -> dict[str, str]:
    """Return ``{vault-relative-posix-path: content}`` for every ``.md`` note.

    Read-only. When *folder* is given, only that subtree is loaded (path-escape
    checked via :func:`resolve_note`). A missing base directory yields ``{}``.
    """
    root = Path(vault).resolve()
    base = resolve_note(Path(vault), folder) if folder else root
    notes: dict[str, str] = {}
    if not base.exists():
        return notes
    for path in sorted(base.rglob("*.md")):
        rel = path.resolve().relative_to(root).as_posix()
        notes[rel] = path.read_text(encoding="utf-8")
    return notes
