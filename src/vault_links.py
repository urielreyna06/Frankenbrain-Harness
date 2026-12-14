"""Audit Obsidian ``[[wikilinks]]`` across the vault.

Pure link extraction + broken-link detection over a ``{relpath: content}``
mapping, plus a thin filesystem layer using ``_vault.load_notes``. Read-only.
Targets match notes by filename stem (``[[spec-handoff]]`` -> ``spec-handoff.md``).

Spec: vault ``10_Specs/spec-vault-links.md``.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

try:
    from src._vault import load_notes
    from src.vault_resolve import resolve_vault_arg
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import load_notes  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]

_WIKILINK = re.compile(r"\[\[([^\[\]]+?)\]\]")

# Fenced blocks first, then inline spans -- order matters, or a fence's inner
# backticks get treated as span delimiters.
_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,}).*?^[ \t]*\1[ \t]*$", re.S | re.M)
_CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.S)


def strip_code(text: str) -> str:
    """Blank out fenced code blocks and inline code spans.

    A wikilink inside backticks is being *displayed*, not *made*: specs quote
    ``[[impl-<name>]]`` to document the syntax, and templates show a rendered
    example containing ``[[checkpoint_name]]``. Counting those as broken makes
    the audit mostly false positives, and an audit with an 86% false-positive
    rate is one nobody runs -- which costs more than the links it would catch.

    Replaced with spaces rather than removed, so byte offsets stay usable.
    """
    text = _FENCE.sub(lambda m: " " * len(m.group(0)), text)
    return _CODE_SPAN.sub(lambda m: " " * len(m.group(0)), text)


def extract_links(text: str) -> list[str]:
    """Return wikilink targets in order, deduplicated.

    Strips ``|alias``, ``#heading``, and ``^block-ref`` suffixes; ignores empty
    targets. Links inside code spans or fenced blocks are not links (see
    :func:`strip_code`).
    """
    seen: set[str] = set()
    targets: list[str] = []
    for raw in _WIKILINK.findall(strip_code(text)):
        target = raw.split("|", 1)[0].split("#", 1)[0].split("^", 1)[0].strip()
        if target and target not in seen:
            seen.add(target)
            targets.append(target)
    return targets


def _in_dot_directory(relpath: str) -> bool:
    """True when any path segment starts with a dot.

    ``.obsidian/``, ``.claude/`` and ``.claudian/`` hold application config, not
    vault content -- the vault's own ``.gitignore`` excludes them. Their notes
    are still loaded as *link targets* (a real note may legitimately point into
    one); they are just not audited as *sources*, because third-party prompt
    files are full of illustrative ``[[folder/note.md]]`` examples we neither own
    nor can fix.
    """
    return any(part.startswith(".") for part in Path(relpath).parts[:-1])


def find_broken_links(
    notes: dict[str, str], existing: set[str]
) -> dict[str, list[str]]:
    """Map each note path to its sorted missing targets (notes with none omitted)."""
    broken: dict[str, list[str]] = {}
    for path in sorted(notes):
        missing = sorted(t for t in extract_links(notes[path]) if t not in existing)
        if missing:
            broken[path] = missing
    return broken


class AuditResult(NamedTuple):
    """Broken links, plus how much was looked at to find them.

    The second field is the point. Until 2026-08-05 this module reported only
    ``0 broken link(s) in 0 note(s).`` -- byte-identical, exit 0, whether pointed
    at the real vault or at a directory that does not exist. A clean result and a
    scan of nothing were indistinguishable, so "0 broken" carried no information
    and the verify step that depended on it proved nothing.

    Same defect class as ``usage_report`` searching for a tool named ``Task``
    that this harness calls ``Agent``: a zero that cannot fail loudly is not a
    measurement.
    """

    broken: dict[str, list[str]]
    notes_audited: int
    notes_loaded: int


def audit_vault(vault: str | Path) -> AuditResult:
    """Load every note under *vault* and report broken wikilinks with coverage."""
    notes = load_notes(Path(vault))
    existing = {Path(rel).stem for rel in notes}
    audited = {rel: text for rel, text in notes.items() if not _in_dot_directory(rel)}
    return AuditResult(find_broken_links(audited, existing), len(audited), len(notes))


def audit_links(vault: str | Path) -> dict[str, list[str]]:
    """Load every note under *vault* and report broken wikilinks by note."""
    return audit_vault(vault).broken


#: The line in ``session-pack.md`` that the whole re-entry chain hangs off.
#: Optional ``(<project>)`` qualifier: one line per project when several share
#: the pack. Unqualified ``Latest checkpoint:`` keeps its original meaning.
_POINTER = re.compile(r"Latest checkpoint(?:\s*\(([^)]+)\))?:\s*\[\[([^\]]+)\]\]")

#: ``session-pack.md`` tracks this brain's own work. Other projects indexed in
#: ``active-projects.md`` keep their own re-entry note and checkpoint chain.
_OWN_PROJECT = "frankenbrain"
_PROJECT_FIELD = re.compile(r"^project:\s*[\"']?([^\"'\s]+)", re.MULTILINE)


def _is_foreign_checkpoint(path: Path) -> bool:
    """True when the checkpoint's frontmatter names a project other than this brain.

    2026-10-16: a Tópicos II checkpoint made the audit report the pack as stale,
    although the pack tracks frankenbrain and that project has its own re-entry
    note. A checkpoint opts out by declaring ``project: <name>``; one without the
    field still counts, so existing checkpoints keep their current meaning.
    """
    text = path.read_text(encoding="utf-8", errors="replace")
    if not text.startswith("---"):
        return False
    end = text.find("\n---", 3)
    match = _PROJECT_FIELD.search(text[: end if end != -1 else 0])
    return bool(match) and match.group(1).lower() != _OWN_PROJECT


def _own_checkpoint_names(checkpoints: Path, keep: str | None = None) -> list[str]:
    """Checkpoint stems that belong to this brain's chain (plus *keep*), sorted."""
    return sorted(
        p.stem
        for p in checkpoints.glob("*.md")
        if p.stem == keep or not _is_foreign_checkpoint(p)
    )


#: Project a checkpoint counts for when nothing identifies it.
_DEFAULT_PROJECT = "fbk"
_PROJECT_ALIASES = {"frankenbrain": "fbk"}
#: Name slug (``YYYY-MM-DD_<slug>-...``) -> project. Explicit on purpose: an
#: unknown slug such as ``cierre`` must not invent a project.
_SLUG_PROJECTS = {"fbk": "fbk", "rumbo": "rumbo"}
_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}[_-]")


def _norm_project(name: str) -> str:
    key = name.strip().lower()
    return _PROJECT_ALIASES.get(key, key)


def _checkpoint_project(path: Path) -> str:
    """Project a checkpoint belongs to, for per-project pointers.

    Order: frontmatter ``project:`` field, then the name slug (first ``-`` token
    after the date prefix, via ``_SLUG_PROJECTS``), then ``fbk``.
    """
    text = path.read_text(encoding="utf-8", errors="replace")
    if text.startswith("---"):
        end = text.find("\n---", 3)
        match = _PROJECT_FIELD.search(text[: end if end != -1 else 0])
        if match:
            return _norm_project(match.group(1))
    slug = _DATE_PREFIX.sub("", path.stem).split("-", 1)[0].lower()
    return _SLUG_PROJECTS.get(slug, _DEFAULT_PROJECT)


def _pack_pointers(pack_text: str) -> list[tuple[str | None, str]]:
    """``(project | None, checkpoint)`` for every ``Latest checkpoint`` line."""
    return [
        (_norm_project(proj) if proj else None, name.strip())
        for proj, name in _POINTER.findall(pack_text)
    ]


def _comparable_names(
    checkpoints: Path, project: str | None, pointed: str
) -> list[str]:
    """Checkpoint stems *pointed* must be compared against, excluding itself."""
    if project is None:
        names = _own_checkpoint_names(checkpoints, keep=pointed)
    else:
        names = sorted(
            p.stem
            for p in checkpoints.glob("*.md")
            if p.stem == pointed or _checkpoint_project(p) == project
        )
    return [n for n in names if n != pointed]


def stale_pointer(vault: str | Path) -> tuple[str | None, list[str]]:
    """Return the checkpoint the pack points at, and any that sort *after* it.

    ``backlog.md`` B14. On 2026-08-05 the pack's ``Latest checkpoint:`` line was one
    note behind, so the documented re-entry path -- pack, then project-context, then
    the checkpoint it names -- did not reach the active task. A fresh session found
    the task only by listing the directory.

    **This failure is invisible to every other check.** A stale pointer resolves to a
    real note, so ``find_broken_links`` reports nothing; it disagrees with no command
    output, so P10 never fires. It is internally consistent and silently wrong --
    the same shape as the four instruments that were confidently wrong that day, an
    absence of disagreement read as agreement.

    **Stated assumption: checkpoint names sort chronologically.** They are
    ``YYYY-MM-DD`` prefixed, so lexical order is date order. That is why this returns
    the *list* of later notes rather than a boolean -- if the assumption is wrong for
    some name, the reader can see it in the output and judge, instead of trusting a
    verdict built on an ordering nobody checked. Filename convention is itself an
    open `Status: Proposed` decision, so this must not depend on it silently.

    Returns ``(None, [])`` when there is nothing to check -- no pack, no pointer, or
    no checkpoints directory. Absence of a pointer is not staleness.
    """
    root = Path(vault)
    pack = root / "00_System" / "session-pack.md"
    checkpoints = root / "20_Checkpoints"
    if not pack.is_file() or not checkpoints.is_dir():
        return None, []

    pointers = _pack_pointers(pack.read_text(encoding="utf-8", errors="replace"))
    if not pointers:
        return None, []

    # With several projects, report the first stale pointer (else the first).
    first: tuple[str, list[str]] | None = None
    for project, pointed in pointers:
        later = [
            n for n in _comparable_names(checkpoints, project, pointed) if n > pointed
        ]
        if later:
            return pointed, later
        first = first or (pointed, [])
    return first or (None, [])


#: Seconds a batched git subprocess may take before its evidence is treated as
#: unavailable. One call answers every checkpoint at once (the "82 git
#: processes" problem), so it needs more headroom than a single-path lookup.
#: A distinct constant from ``_vault.py``'s own git timeout -- that one guards
#: the write path (HEAD checks); this one is a read-only provenance lookup,
#: and the two should stay free to diverge independently.
_GIT_BATCH_TIMEOUT = 30


def _git_added_dates(vault: Path, checkpoints_rel: str) -> dict[str, datetime]:
    """First-add author-date for every checkpoint under *checkpoints_rel*.

    One ``git log`` call answers all checkpoints at once instead of one
    subprocess per checkpoint. A path absent from the result has no evidence:
    not a git repository, git unavailable/times out, or never committed --
    including a file written this session but not yet through
    ``vault_git_snapshot``. Uses ``--diff-filter=A``; git lists newest-first,
    so the last occurrence of a path wins -- a later edit never shifts a
    checkpoint's recorded creation forward (checkpoints are append-only by
    ``spec-handoff.md``, so first-added and last-edited coincide in practice).

    Deliberately not ``current_head()`` (backlog decision, Ronda 13): a HEAD
    SHA answers "is there a commit", not "when was this file created" --
    conflating the two would silently misdate every file to whatever the
    *latest* unrelated commit happened to be.
    """
    if not checkpoints_rel:
        return {}
    try:
        completed = subprocess.run(
            [
                "git",
                "-C",
                str(vault),
                "log",
                "--diff-filter=A",
                "--format=%aI",
                "--name-only",
                "--",
                f"{checkpoints_rel}/",
            ],
            capture_output=True,
            text=True,
            timeout=_GIT_BATCH_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if completed.returncode != 0:
        return {}
    dates: dict[str, datetime] = {}
    current: datetime | None = None
    for line in completed.stdout.splitlines():
        if not line.strip():
            continue
        try:
            current = datetime.fromisoformat(line)
            continue
        except ValueError:
            pass
        if current is not None:
            dates[line] = current
    return dates


def _mtime_at(path: Path) -> datetime | None:
    """*path*'s filesystem mtime as a timezone-aware datetime, or ``None``."""
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    except OSError:
        return None


class _Basis(NamedTuple):
    """One checkpoint's creation evidence: a timestamp plus its source."""

    timestamp: datetime | None
    source: str  # "git" | "mtime" | "none"


def _checkpoint_basis(
    vault: Path,
    checkpoints_dir: Path,
    name: str,
    git_dates: dict[str, datetime],
) -> _Basis:
    """Git-first, mtime-fallback creation evidence for checkpoint *name*."""
    relpath = f"{checkpoints_dir.relative_to(vault).as_posix()}/{name}.md"
    git_ts = git_dates.get(relpath)
    if git_ts is not None:
        return _Basis(git_ts, "git")
    mtime_ts = _mtime_at(checkpoints_dir / f"{name}.md")
    if mtime_ts is not None:
        return _Basis(mtime_ts, "mtime")
    return _Basis(None, "none")


def _compare(
    pointed_basis: _Basis, candidate_basis: _Basis, pointed: str, candidate: str
) -> tuple[bool | None, str]:
    """Is *candidate* newer than *pointed*? Returns ``(is_newer, source)``.

    ``is_newer`` is ``None`` when both sides have timestamp evidence that
    ties exactly -- never resolved by an arbitrary winner. ``source`` is
    ``"git"`` only when *both* sides resolved via git; any mtime
    contribution on either side downgrades the pair to ``"mtime"``. Falls to
    lexicographic name order only when at least one side has no timestamp
    evidence at all.
    """
    if pointed_basis.timestamp is not None and candidate_basis.timestamp is not None:
        if candidate_basis.timestamp == pointed_basis.timestamp:
            return None, "unverifiable"
        is_newer = candidate_basis.timestamp > pointed_basis.timestamp
        if pointed_basis.source == "git" and candidate_basis.source == "git":
            return is_newer, "git"
        return is_newer, "mtime"
    return candidate > pointed, "lexicographic"


@dataclass(frozen=True)
class CheckpointOrdering:
    """A confidence-graded verdict on whether the pack's pointer is stale.

    Sibling of :func:`stale_pointer`, not a replacement -- that function's
    tuple API is unchanged and still used wherever lexicographic-only
    ordering is enough (backlog decision, Ronda 13).

    ``is_stale``: ``True``/``False`` when evidence resolved it; ``None``
    when there is nothing to check (no pointer, no checkpoints) or every
    candidate tied unverifiably.
    ``ordering_source``: ``"git"`` / ``"mtime"`` / ``"lexicographic"`` /
    ``"unverifiable"`` -- the *strongest* evidence behind ``newer``. Any
    ``"git"`` hit alone is enough to report ``"git"``, matching the rule
    that git-confirmed staleness must not be diluted by weaker corroborating
    evidence on other candidates.
    ``confidence``: ``"high"`` only for a pure-git verdict; ``"low"`` for
    mtime/lexicographic; ``"none"`` when nothing could be determined.
    ``reason``: human-readable explanation, always populated.
    ``newer``: checkpoint names genuinely determined to postdate the
    pointer, sorted. Ties are never included here.
    """

    is_stale: bool | None
    ordering_source: str
    confidence: str
    reason: str
    pointed: str | None
    newer: list[str]
    project: str | None = None


def checkpoint_ordering(vault: str | Path) -> CheckpointOrdering:
    """Confidence-graded staleness check for the pack's ``Latest checkpoint:``.

    Backlog decision, Ronda 13 (2026-08-15): filename-only ordering
    (``stale_pointer``) silently assumes checkpoint names sort
    chronologically, which is wrong for 7 of 9 same-day checkpoint groups
    measured in the real vault. This layers evidence instead of asserting
    it: git creation timestamp (high confidence) -> mtime fallback (low,
    used when git is unavailable or a checkpoint is not yet committed) ->
    lexicographic fallback (low, used only when neither timestamp source is
    available). Never writes anything.
    """
    vault = Path(vault)
    pack = vault / "00_System" / "session-pack.md"
    checkpoints_dir = vault / "20_Checkpoints"
    if not pack.is_file() or not checkpoints_dir.is_dir():
        return CheckpointOrdering(
            None, "unverifiable", "none", "no session-pack pointer to check", None, []
        )

    pointers = _pack_pointers(pack.read_text(encoding="utf-8", errors="replace"))
    if not pointers:
        return CheckpointOrdering(
            None,
            "unverifiable",
            "none",
            "session-pack has no Latest checkpoint pointer",
            None,
            [],
        )

    # Each project's pointer is judged against its own checkpoints only. The
    # verdict reported is the worst: stale, else unverifiable, else fresh.
    verdicts = [
        _ordering_for(vault, checkpoints_dir, pointed, project)
        for project, pointed in pointers
    ]
    for wanted in (True, None):
        for verdict in verdicts:
            if verdict.is_stale is wanted:
                return verdict
    return verdicts[0]


def _ordering_for(
    vault: Path, checkpoints_dir: Path, pointed: str, project: str | None
) -> CheckpointOrdering:
    """:func:`checkpoint_ordering` for one pointer (see there for the rules)."""
    names = _comparable_names(checkpoints_dir, project, pointed)
    if not names:
        return CheckpointOrdering(
            False,
            "unverifiable",
            "none",
            "no other checkpoints to compare against",
            pointed,
            [],
            project,
        )

    git_dates = _git_added_dates(vault, checkpoints_dir.relative_to(vault).as_posix())
    pointed_basis = _checkpoint_basis(vault, checkpoints_dir, pointed, git_dates)

    git_newer: list[str] = []
    weak_newer: list[str] = []
    weak_source = "mtime"
    tied: list[str] = []
    used_git_only = True

    for name in names:
        candidate_basis = _checkpoint_basis(vault, checkpoints_dir, name, git_dates)
        is_newer, source = _compare(pointed_basis, candidate_basis, pointed, name)
        if is_newer is None:
            tied.append(name)
            continue
        if source != "git":
            used_git_only = False
            weak_source = source
        if is_newer:
            (git_newer if source == "git" else weak_newer).append(name)

    if git_newer:
        newer = sorted(git_newer + weak_newer)
        return CheckpointOrdering(
            True,
            "git",
            "high",
            f"git creation history shows {len(git_newer)} checkpoint(s) "
            f"added after {pointed!r}",
            pointed,
            newer,
            project,
        )
    if weak_newer:
        return CheckpointOrdering(
            True,
            weak_source,
            "low",
            f"{weak_source} order (not git) shows {len(weak_newer)} "
            f"checkpoint(s) appearing after {pointed!r}; not confirmed by git",
            pointed,
            sorted(weak_newer),
            project,
        )
    if tied:
        return CheckpointOrdering(
            None,
            "unverifiable",
            "none",
            f"{len(tied)} checkpoint(s) tied with {pointed!r} on every "
            "available timestamp; cannot determine order",
            pointed,
            [],
            project,
        )
    return CheckpointOrdering(
        False,
        "git" if used_git_only else weak_source,
        "high" if used_git_only else "low",
        f"no checkpoint found to postdate {pointed!r}",
        pointed,
        [],
        project,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Report broken Obsidian wikilinks across the vault."
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root directory. Default: VAULT_ROOT, then the workspace descriptor.",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)
    vault = resolve_vault_arg(args.vault)
    result = audit_vault(vault)
    for path in sorted(result.broken):
        for target in result.broken[path]:
            print(f"{path} -> [[{target}]]")

    total = sum(len(v) for v in result.broken.values())
    print(
        f"Audited {result.notes_audited} note(s) "
        f"({result.notes_loaded} loaded) under {vault}.",
        file=sys.stderr,
    )
    print(
        f"{total} broken link(s) in {len(result.broken)} note(s).",
        file=sys.stderr,
    )

    if result.notes_audited == 0:
        # A clean bill of health over nothing is the failure this reports on.
        print(
            "Scanned no notes -- this is not a pass. Check --vault points at a "
            "real vault.",
            file=sys.stderr,
        )
        sys.exit(2)

    # B14. Checked here rather than in audit_vault because it is a different kind
    # of defect: not a link that points nowhere, but a link that points somewhere
    # real and stale. Nothing else in this audit can see it.
    #
    # The verdict comes from checkpoint_ordering (git-first evidence), not the
    # older stale_pointer (filename-only). Filename order was silently wrong for
    # 7 of 9 same-day checkpoint groups measured in the real vault (Ronda 13):
    # B19 sorts after B15 by name, but git records B15 added later.
    ordering = checkpoint_ordering(vault)
    project_tag = f" ({ordering.project})" if ordering.project else ""
    if ordering.is_stale:
        print(
            f"STALE RE-ENTRY POINTER{project_tag}: session-pack names "
            f"[[{ordering.pointed}]], but "
            f"{len(ordering.newer)} later checkpoint(s) exist: {', '.join(ordering.newer)}.",
            file=sys.stderr,
        )
        print(
            "  The documented re-entry chain does not reach the newest state. This "
            "resolves to a real note, so link auditing passes and nothing else "
            "contradicts it -- which is why it needs its own check.",
            file=sys.stderr,
        )
        print(
            f"  Evidence: {ordering.ordering_source} ({ordering.confidence} "
            f"confidence). {ordering.reason}",
            file=sys.stderr,
        )
        if ordering.ordering_source != "git":
            print(
                "  Not confirmed by git creation history -- adjudicate before "
                "moving the pointer.",
                file=sys.stderr,
            )
    elif ordering.is_stale is None and ordering.pointed is not None:
        print(
            f"RE-ENTRY POINTER UNVERIFIABLE: session-pack names [[{ordering.pointed}]], "
            f"but checkpoint order cannot be determined. {ordering.reason}",
            file=sys.stderr,
        )

    # Exit codes answer "did it pass"; the messages answer "what is wrong". Both
    # conditions fail the same audit and the output distinguishes them
    # unambiguously, so a separate code would add a branch for callers to get
    # wrong without adding information. Decided 2026-08-05, reversible. An
    # unverifiable tie is not a failure: inventing an order where evidence is
    # unknown would reproduce the false positive this check exists to catch.
    sys.exit(1 if (result.broken or ordering.is_stale) else 0)


if __name__ == "__main__":
    main()
