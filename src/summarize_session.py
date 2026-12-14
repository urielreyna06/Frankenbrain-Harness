"""Summarise a Claude Code session transcript into a checkpoint note.

Deterministic and extractive: parsing + rendering are pure (no LLM, no network,
no wall-clock in the pure layer), so output is byte-stable and unit-testable.
The filesystem write is delegated to ``log_session`` so path safety, no-clobber,
slug validation, and the ``20_Checkpoints/`` placement are not re-implemented.

Spec: vault ``10_Specs/spec-session-summary.md``.
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

try:
    from src.log_session import log_session
    from src.vault_resolve import resolve_vault_arg
except ImportError:  # pragma: no cover - direct-invocation fallback
    from log_session import log_session  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]

DEFAULT_SLUG = "session-summary"
NOTE_TYPE = "session-summary"
_FILE_TOOLS: frozenset[str] = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
_FILE_PATH_KEYS: tuple[str, ...] = ("file_path", "notebook_path")


# --------------------------------------------------------------------------- #
# Pure helpers
# --------------------------------------------------------------------------- #
def _parse_date(timestamp: object) -> str | None:
    """Return an ISO ``YYYY-MM-DD`` date from an ISO-8601 *timestamp*, else None."""
    if not isinstance(timestamp, str):
        return None
    try:
        cleaned = timestamp.replace("Z", "+00:00")
        return datetime.datetime.fromisoformat(cleaned).date().isoformat()
    except ValueError:
        try:
            return datetime.date.fromisoformat(timestamp[:10]).isoformat()
        except ValueError:
            return None


def _blocks(content: object) -> list[dict]:
    """Return the dict blocks of a list *content*, or an empty list."""
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def _human_text(content: object) -> str | None:
    """Return human-authored text for a user turn, or None if it is not one.

    A human turn is a string content, or a block list containing at least one
    ``text`` block. A list with only ``tool_result`` blocks is not a human turn.
    """
    if isinstance(content, str):
        return content
    texts = [
        b["text"]
        for b in _blocks(content)
        if b.get("type") == "text" and isinstance(b.get("text"), str)
    ]
    return "\n".join(texts) if texts else None


def _first_line(text: str) -> str:
    """Return the first non-empty, stripped line of *text* (or "")."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


# --------------------------------------------------------------------------- #
# Pure core
# --------------------------------------------------------------------------- #
def extract_facts(records: list[dict]) -> dict:
    """Extract a normalized summary dict from raw transcript *records*.

    Tolerant of missing/optional fields and non-dict entries (input validation).
    """
    tasks: list[str] = []
    files: set[str] = set()
    tools: set[str] = set()
    user_messages = 0
    assistant_messages = 0
    tool_calls = 0
    date: str | None = None

    for record in records:
        if not isinstance(record, dict):
            continue
        if date is None:
            date = _parse_date(record.get("timestamp"))

        rtype = record.get("type")
        if rtype not in ("user", "assistant"):
            continue
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")

        if rtype == "user":
            text = _human_text(content)
            if text is None:
                continue
            user_messages += 1
            first = _first_line(text)
            if first:
                tasks.append(first)
            continue

        assistant_messages += 1
        for block in _blocks(content):
            if block.get("type") != "tool_use":
                continue
            tool_calls += 1
            name = block.get("name")
            if isinstance(name, str) and name:
                tools.add(name)
            if name in _FILE_TOOLS:
                inp = block.get("input")
                if isinstance(inp, dict):
                    for key in _FILE_PATH_KEYS:
                        value = inp.get(key)
                        if isinstance(value, str) and value:
                            files.add(value)
                            break

    return {
        "tasks": tasks,
        "files_modified": sorted(files),
        "tools_used": sorted(tools),
        "stats": {
            "user_messages": user_messages,
            "assistant_messages": assistant_messages,
            "tool_calls": tool_calls,
        },
        "date": date,
    }


def _bullets(items: list[str]) -> list[str]:
    return [f"- {item}" for item in items] if items else ["_none_"]


def _render(facts: dict) -> str:
    """Render *facts* into a deterministic checkpoint note (canonical frontmatter)."""
    date = facts["date"]
    title = f"Session Summary {date}" if date else "Session Summary"
    stats = facts["stats"]
    tools = facts["tools_used"]

    lines = [
        "---",
        f"title: {title}",
        f"type: {NOTE_TYPE}",
        "tags: [session, summary]",
        "---",
        "",
        f"# {title}",
        "",
        "## Tasks",
        "",
        *_bullets(facts["tasks"]),
        "",
        "## Files Modified",
        "",
        *_bullets(facts["files_modified"]),
        "",
        "## Tools Used",
        "",
        ", ".join(tools) if tools else "_none_",
        "",
        "## Stats",
        "",
        f"- User messages: {stats['user_messages']}",
        f"- Assistant messages: {stats['assistant_messages']}",
        f"- Tool calls: {stats['tool_calls']}",
        "",
    ]
    return "\n".join(lines)


def summarize_transcript(records: list[dict]) -> str:
    """Pure entry point: extract facts from *records* and render the note."""
    return _render(extract_facts(records))


# --------------------------------------------------------------------------- #
# Thin IO layer
# --------------------------------------------------------------------------- #
def _read_records(path: Path) -> list[dict]:
    """Parse a transcript ``.jsonl`` into dict records (blank/malformed skipped)."""
    text = path.read_text(encoding="utf-8")  # FileNotFoundError if missing
    records: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            records.append(obj)
    return records


def summarize_session(
    path: str | Path,
    vault: str | Path,
    *,
    slug: str | None = None,
    date: datetime.date | None = None,
    force: bool = False,
) -> str:
    """Read transcript at *path*, render a summary, write it under the vault.

    Returns the vault-relative note path. The note lands in ``20_Checkpoints/``
    as ``<date>_<slug>.md`` via ``log_session``; *date* falls back to the
    transcript's first timestamp, then today.

    Raises:
        FileNotFoundError: the transcript path does not exist.
        ValueError: *slug* is empty after slugify, or the path escapes the vault.
        FileExistsError: the note already exists and *force* is False.
    """
    facts = extract_facts(_read_records(Path(path)))
    content = _render(facts)

    effective_date = date
    if effective_date is None and facts["date"]:
        effective_date = datetime.date.fromisoformat(facts["date"])

    return log_session(
        Path(vault),
        slug or DEFAULT_SLUG,
        content,
        date=effective_date,
        force=force,
    )


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Summarise a Claude Code transcript into a checkpoint note."
    )
    parser.add_argument("transcript", help="Path to the session transcript .jsonl.")
    parser.add_argument(
        "--slug",
        default=None,
        help=f"Filename slug (default: {DEFAULT_SLUG}).",
    )
    parser.add_argument(
        "--date",
        type=datetime.date.fromisoformat,
        default=None,
        help="Date override YYYY-MM-DD (default: transcript date, else today).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite the note if it already exists.",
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
    try:
        relative_path = summarize_session(
            args.transcript,
            resolve_vault_arg(args.vault),
            slug=args.slug,
            date=args.date,
            force=args.force,
        )
        print(f"Written: {relative_path}")
    except (FileNotFoundError, ValueError, FileExistsError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
