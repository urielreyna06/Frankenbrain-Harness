"""Rewrite 00_System/session-pack.md with current state.

Pure layer:
  build_session_pack  -- render Markdown from structured data (no I/O).

IO layer:
  update_session_pack -- read checkpoint, call build, write file.
  _read_checkpoint_title -- extract frontmatter title from a checkpoint note.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

try:
    from src._vault import (
        VaultMovedError,
        atomic_write_text,
        current_head as _current_head,
        file_has_uncommitted_changes,
        resolve_note,
    )
    from src.telemetry import emit_vault_write_applied, emit_vault_write_rejected
    from src.vault_git_snapshot import snapshot_vault, VaultSnapshotError
    from src.vault_lock import (
        DEFAULT_TIMEOUT_SECONDS as DEFAULT_LOCK_TIMEOUT,
        LockTimeout,
        writer_lock,
    )
    from src.vault_links import _DEFAULT_PROJECT, _norm_project
    from src.vault_resolve import resolve_vault_arg
except ImportError:
    from _vault import (  # type: ignore[no-redef]
        VaultMovedError,
        atomic_write_text,
        current_head as _current_head,
        file_has_uncommitted_changes,
        resolve_note,
    )
    from telemetry import (  # type: ignore[no-redef]
        emit_vault_write_applied,
        emit_vault_write_rejected,
    )
    from vault_git_snapshot import (  # type: ignore[no-redef]
        snapshot_vault,
        VaultSnapshotError,
    )
    from vault_lock import (  # type: ignore[no-redef]
        DEFAULT_TIMEOUT_SECONDS as DEFAULT_LOCK_TIMEOUT,
        LockTimeout,
        writer_lock,
    )
    from vault_links import (  # type: ignore[no-redef]
        _DEFAULT_PROJECT,
        _norm_project,
    )
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]

#: Re-exported so ``from src.update_session_pack import VaultMovedError`` and
#: monkeypatching ``src.update_session_pack.atomic_write_text`` keep working.
#: The definitions live in ``_vault`` -- one guard, reused, not copied.
__all__ = [
    "VaultMovedError",
    "atomic_write_text",
    "build_session_pack",
    "merge_session_pack",
    "update_session_pack",
]


#: The one file this bridge rewrites. Named once so the guard, the telemetry
#: and the rejection message cannot disagree about what was refused.
SESSION_PACK_PATH = "00_System/session-pack.md"


def _session_pack_has_uncommitted_changes(vault: Path) -> bool:
    """True when ``00_System/session-pack.md`` is tracked and locally modified.

    A named wrapper over the shared check, kept because this bridge always asks
    about the same one file and the call sites read better for it.
    """
    return file_has_uncommitted_changes(vault, SESSION_PACK_PATH)


def _read_checkpoint_title(checkpoint_path: Path) -> str:
    """Extract frontmatter title from a checkpoint note. Fallback: filename stem."""
    content = checkpoint_path.read_text(encoding="utf-8")
    if not content.startswith("---"):
        return checkpoint_path.stem
    end = content.find("---", 3)
    if end == -1:
        return checkpoint_path.stem
    for line in content[3:end].splitlines():
        line = line.strip()
        if line.startswith("title:"):
            val = line[len("title:") :].strip().strip('"')
            return val
    return checkpoint_path.stem


def _read_text_exact(path: Path) -> str:
    """Read *path* without newline translation (CRLF stays CRLF)."""
    with path.open("r", encoding="utf-8", newline="") as fh:
        return fh.read()


_LIST_MARKER = re.compile(r"^\s*(?:[-*+]\s|\d+[.)]\s)")


def _as_list_item(line: str) -> str:
    """Prefix a bare line with '- ' so it renders as a list item.

    Lines that already carry a Markdown list marker ('-', '*', '+', '1.', '1)')
    are returned unchanged, so a caller may keep a numbered list numbered.
    Without this, bare lines joined by newlines collapse into one run-on
    paragraph -- valid Markdown, wrong document.
    """
    stripped = line.strip()
    if not stripped:
        return line
    if _LIST_MARKER.match(line):
        return line
    return f"- {stripped}"


_PROJECT_POINTER = re.compile(
    r"^[ \t]*Latest checkpoint \(([^)]+)\):\s*\[\[([^\]]+)\]\]", re.MULTILINE
)
_REENTRY_TARGET = re.compile(
    r"Re-entry: this pack -> \[\[project-context\]\] -> \[\[([^\]]+)\]\]"
)


def _state_block(
    checkpoint_name: str, project: str | None, existing_pack: str | None
) -> str:
    """The ``Re-entry`` / ``Latest checkpoint`` lines of the State section.

    Without *project*: the original two-line form. With *project*: one
    ``Latest checkpoint (<project>)`` line per project, in existing order; only
    *project*'s line is replaced (or appended). The ``Re-entry`` line follows
    the default project (``fbk``); another project keeps the existing target.
    """
    if project is None:
        return (
            f"- Re-entry: this pack -> [[project-context]] ->"
            f" [[{checkpoint_name}]].\n"
            f"  Latest checkpoint: [[{checkpoint_name}]].\n"
        )
    existing = existing_pack or ""
    pointers = [(m.group(1), m.group(2)) for m in _PROJECT_POINTER.finditer(existing)]
    mine = _norm_project(project)
    updated = [
        (label, checkpoint_name if _norm_project(label) == mine else name)
        for label, name in pointers
    ]
    if mine not in {_norm_project(label) for label, _ in pointers}:
        updated.append((project.strip(), checkpoint_name))
    reentry = _REENTRY_TARGET.search(existing)
    target = (
        checkpoint_name
        if mine == _DEFAULT_PROJECT or reentry is None
        else reentry.group(1)
    )
    lines = [f"- Re-entry: this pack -> [[project-context]] -> [[{target}]]."]
    lines += [f"  Latest checkpoint ({label}): [[{name}]]." for label, name in updated]
    return "\n".join(lines) + "\n"


_LATEST_LINE = re.compile(
    r"^([ \t]*Latest checkpoint(?: \(([^)]+)\))?: \[\[)([^\]]+)(\]\])",
    re.MULTILINE,
)
_REENTRY_LINE = re.compile(
    r"(Re-entry: this pack -> \[\[project-context\]\] -> \[\[)([^\]]+)(\]\])"
)
_MANAGED_SECTIONS = (
    "## Files touched (latest block)",
    "## Open questions",
    "## Validation",
)


def _replace_section_body(text: str, heading: str, body: str) -> str:
    """Replace the body of *heading* if present; otherwise return *text* as is."""
    pattern = re.compile(
        r"^" + re.escape(heading) + r"[ \t]*\r?\n(.*?)(?=^## |\Z)",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(text)
    if match is None:
        return text
    nl = "\r\n" if "\r\n" in match.group(0) else "\n"
    tail = nl if match.end() < len(text) else ""
    new_body = nl + body.replace("\n", nl) + nl + tail
    return text[: match.start(1)] + new_body + text[match.end(1) :]


def _merge_pointers(text: str, checkpoint_name: str, project: str | None) -> str:
    """Set this project's pointer lines in *text*; touch nothing else."""
    nl = "\r\n" if "\r\n" in text else "\n"
    mine = _norm_project(project) if project else _DEFAULT_PROJECT
    # An unlabeled legacy line belongs to the default project.
    owned = {
        _norm_project(m.group(2)) if m.group(2) else _DEFAULT_PROJECT
        for m in _LATEST_LINE.finditer(text)
    }
    move_reentry = mine == _DEFAULT_PROJECT or _REENTRY_LINE.search(text) is None

    def _set_latest(m: re.Match[str]) -> str:
        label = m.group(2)
        owner = _norm_project(label) if label else _DEFAULT_PROJECT
        if owner != mine:
            return m.group(0)
        return m.group(1) + checkpoint_name + m.group(4)

    out = _LATEST_LINE.sub(_set_latest, text)
    if move_reentry:
        out = _REENTRY_LINE.sub(
            lambda m: m.group(1) + checkpoint_name + m.group(3), out, count=1
        )
    label = f" ({project.strip()})" if project else ""
    line = f"  Latest checkpoint{label}: [[{checkpoint_name}]]."
    if mine not in owned:
        anchor = None
        for anchor in _LATEST_LINE.finditer(out):
            pass
        anchor = anchor or _REENTRY_LINE.search(out)
        if anchor is not None:
            eol = out.find("\n", anchor.end())
            if eol == -1:
                out += nl
                eol = len(out) - len(nl)
            eol = eol - 1 if out[eol - 1 : eol] == "\r" else eol
            out = out[:eol] + nl + line + out[eol:]
    if _REENTRY_LINE.search(out) is None:
        entry = (
            f"- Re-entry: this pack -> [[project-context]] -> [[{checkpoint_name}]]."
        )
        first = _LATEST_LINE.search(out)
        if first is not None:
            out = out[: first.start()] + entry + nl + out[first.start() :]
        else:
            if out and not out.endswith("\n"):
                out += nl
            out += f"{nl}## State / focus / next{nl}{nl}{entry}{nl}{line}{nl}"
    return out


def merge_session_pack(
    existing: str,
    checkpoint_name: str,
    files_touched: list[str],
    open_questions: list[str],
    *,
    test_count: int,
    black_clean: bool = True,
    black_files: int = 0,
    project: str | None = None,
) -> str:
    """Conservative update of an existing pack. Pure, idempotent.

    Rewrites only what the bridge owns: the ``Re-entry`` / ``Latest checkpoint``
    lines of *project* and the bodies of the Files touched / Open questions /
    Validation sections *when those headings exist*. Everything else
    (frontmatter, titles, manual sections, unknown lines, order) is kept byte
    for byte.
    """
    black_status = (
        f"clean ({black_files} files)"
        if black_clean
        else f"would reformat {black_files} file(s)"
    )
    ft = "\n".join(_as_list_item(line) for line in files_touched) or "- _none_"
    oq = "\n".join(_as_list_item(line) for line in open_questions) or "- _none_"
    bodies = {
        _MANAGED_SECTIONS[0]: ft,
        _MANAGED_SECTIONS[1]: oq,
        _MANAGED_SECTIONS[2]: (
            f"- `black --check src tests` -- {black_status}.\n"
            f"- Full suite **{test_count} passed, 0 failures**."
        ),
    }
    text = existing
    for heading, body in bodies.items():
        text = _replace_section_body(text, heading, body)
    return _merge_pointers(text, checkpoint_name, project)


def build_session_pack(
    checkpoint_title: str,
    checkpoint_name: str,
    files_touched: list[str],
    open_questions: list[str],
    *,
    test_count: int,
    black_clean: bool = True,
    black_files: int = 0,
    project: str | None = None,
    existing_pack: str | None = None,
) -> str:
    """Return session-pack Markdown content. Pure, idempotent.

    *project* / *existing_pack* select the per-project pointer form (see
    :func:`_state_block`); omitted, the output is the original single pointer.
    """
    black_status = (
        f"clean ({black_files} files)"
        if black_clean
        else f"would reformat {black_files} file(s)"
    )

    ft = "\n".join(_as_list_item(line) for line in files_touched) or "- _none_"
    oq = "\n".join(_as_list_item(line) for line in open_questions) or "- _none_"

    return (
        "---\n"
        "title: Session Pack\n"
        "type: pack\n"
        "tags: [system, pack]\n"
        "---\n"
        "\n"
        "# Session Pack\n"
        "\n"
        "Live operating snapshot. Workflow: [[spec-session-pack]]."
        " Overwritten in place.\n"
        "\n"
        "## Files touched (latest block)\n"
        "\n"
        f"{ft}\n"
        "\n"
        "## Open questions\n"
        "\n"
        f"{oq}\n"
        "\n"
        "## Validation\n"
        "\n"
        f"- `black --check src tests` -- {black_status}.\n"
        f"- Full suite **{test_count} passed, 0 failures**.\n"
        "\n"
        "## State / focus / next\n"
        "\n"
        f"{_state_block(checkpoint_name, project, existing_pack)}"
    )


def update_session_pack(
    vault: Path,
    checkpoint_name: str,
    files_touched: list[str],
    open_questions: list[str],
    *,
    test_count: int,
    black_clean: bool = True,
    black_files: int = 0,
    checkpoint_title: str | None = None,
    snapshot: bool = False,
    expect_head: str | None = None,
    telemetry_path: Path | None = None,
    lock_timeout: float = DEFAULT_LOCK_TIMEOUT,
    session_id: str | None = None,
    run_id: str | None = None,
    project: str | None = None,
) -> Path:
    """Rewrite 00_System/session-pack.md and return its path.

    An existing pack is updated conservatively (:func:`merge_session_pack`):
    only the bridge's own lines change; manual sections are kept byte for byte.
    If *project* is given, only that project's ``Latest checkpoint (<project>)``
    line is set; other projects' lines already in the pack are kept.

    If *checkpoint_title* is None, reads the checkpoint file at
    20_Checkpoints/<checkpoint_name>.md to extract its title.
    If *snapshot* is True, runs snapshot_vault(vault) **after** writing
    session-pack.md so the commit reflects the updated pack state.
    If *expect_head* is not None, refuses to write when the vault's current
    HEAD differs from it (``backlog.md`` B13), raising :class:`VaultMovedError`
    before anything is written. Outside git the check fails open.
    If *telemetry_path* is not None, emits a canonical-envelope event
    (``vault_write_applied`` / ``vault_write_rejected``, U4) for the outcome.
    *session_id* / *run_id*, when given, are carried on those events so the
    session report (U-SR-01) can attribute the write to the session that
    triggered it.

    The precondition checks and the replace share one critical section under
    the cross-process writer lock (U-LOCK-01 / T02): a caller cannot pass the
    checks and then have another process invalidate them before the write.
    The lock is cooperative: it serialises writers that take it, not manual
    edits or external commits that bypass it.
    """
    if checkpoint_title is None:
        checkpoint_path = resolve_note(vault, f"20_Checkpoints/{checkpoint_name}.md")
        checkpoint_title = _read_checkpoint_title(checkpoint_path)

    pack_path = resolve_note(vault, SESSION_PACK_PATH)
    try:
        with writer_lock(vault, timeout=lock_timeout):
            if expect_head is not None:
                actual_head = _current_head(vault)
                if actual_head is not None and actual_head != expect_head:
                    _emit_rejected(
                        telemetry_path,
                        vault,
                        "stale_vault_revision",
                        expect_head,
                        session_id=session_id,
                        run_id=run_id,
                    )
                    raise VaultMovedError(
                        expected_head=expect_head,
                        actual_head=actual_head,
                        path=SESSION_PACK_PATH,
                    )

            if _session_pack_has_uncommitted_changes(vault):
                actual_head = _current_head(vault)
                _emit_rejected(
                    telemetry_path,
                    vault,
                    "target_has_uncommitted_changes",
                    actual_head,
                    session_id=session_id,
                    run_id=run_id,
                )
                raise VaultMovedError(
                    expected_head=actual_head or "unknown",
                    actual_head=actual_head or "unknown",
                    reason="target_has_uncommitted_changes",
                    retryable=False,
                    requires_human_review=True,
                    path=SESSION_PACK_PATH,
                )
            existing = _read_text_exact(pack_path) if pack_path.is_file() else None
            if existing is None:
                content = build_session_pack(
                    checkpoint_title,
                    checkpoint_name,
                    files_touched,
                    open_questions,
                    test_count=test_count,
                    black_clean=black_clean,
                    black_files=black_files,
                    project=project,
                )
            else:
                content = merge_session_pack(
                    existing,
                    checkpoint_name,
                    files_touched,
                    open_questions,
                    test_count=test_count,
                    black_clean=black_clean,
                    black_files=black_files,
                    project=project,
                )
            pack_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(pack_path, content)
    except LockTimeout:
        _emit_rejected(
            telemetry_path,
            vault,
            "writer_lock_timeout",
            None,
            session_id=session_id,
            run_id=run_id,
        )
        raise

    if telemetry_path is not None:
        actual_head = _current_head(vault)
        emit_vault_write_applied(
            telemetry_path,
            path=SESSION_PACK_PATH,
            expected_head=expect_head,
            actual_head=actual_head,
            content=content,
            session_id=session_id,
            run_id=run_id,
        )

    if snapshot:
        snapshot_result = snapshot_vault(vault, only_paths=[pack_path])
        if snapshot_result.files_changed == 0 and snapshot_result.ignored_paths:
            print(
                "snapshot omitido: rutas ignoradas por .gitignore (notas personales locales)"
            )

    return pack_path


def _emit_rejected(
    telemetry_path: Path | None,
    vault: Path,
    reason: str,
    expected_head: str | None,
    *,
    session_id: str | None = None,
    run_id: str | None = None,
) -> None:
    """Emit a ``vault_write_rejected`` telemetry event when configured."""
    if telemetry_path is None:
        return
    actual_head = _current_head(vault)
    retryable = reason == "stale_vault_revision"
    emit_vault_write_rejected(
        telemetry_path,
        path=SESSION_PACK_PATH,
        reason=reason,
        expected_head=expected_head,
        actual_head=actual_head,
        retryable=retryable,
        requires_human_review=not retryable,
        session_id=session_id,
        run_id=run_id,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Rewrite 00_System/session-pack.md with current state."
    )
    parser.add_argument(
        "--checkpoint", required=True, help="Checkpoint name (without .md)."
    )
    parser.add_argument(
        "--files-touched",
        action="append",
        default=[],
        help="One bullet line for Files touched (repeatable).",
    )
    parser.add_argument(
        "--open-questions",
        action="append",
        default=[],
        help="One bullet line for Open questions (repeatable).",
    )
    parser.add_argument(
        "--test-count",
        type=int,
        required=True,
        help="Number of passing tests.",
    )
    parser.add_argument(
        "--black-clean",
        action="store_true",
        default=True,
        help="black check passed (default: true).",
    )
    parser.add_argument(
        "--black-files",
        type=int,
        default=0,
        help="Number of files checked by black.",
    )
    parser.add_argument(
        "--snapshot",
        action="store_true",
        default=False,
        help="Also git-snapshot the vault after updating session-pack.",
    )
    parser.add_argument(
        "--expect-head",
        default=None,
        help="Expected vault HEAD. Refuse to write if the vault has moved.",
    )
    parser.add_argument(
        "--project",
        default=None,
        help="Set only this project's 'Latest checkpoint (<project>)' line.",
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root. Default: VAULT_ROOT, then the workspace descriptor.",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        path = update_session_pack(
            resolve_vault_arg(args.vault),
            args.checkpoint,
            args.files_touched,
            args.open_questions,
            test_count=args.test_count,
            black_clean=args.black_clean,
            black_files=args.black_files,
            snapshot=args.snapshot,
            expect_head=args.expect_head,
            project=args.project,
        )
        print(f"Updated: {path}")
    except VaultMovedError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    except LockTimeout as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    except (FileNotFoundError, ValueError, VaultSnapshotError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
