"""Search Obsidian vault notes by content substring and/or frontmatter tag.

Pure search core (operates on a ``{relpath: content}`` mapping) plus a thin
filesystem layer that loads notes via ``_vault.load_notes``. Read-only.

Spec: vault ``10_Specs/spec-vault-search.md``.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

try:
    from src._vault import load_notes, resolve_note
    from src.frontmatter import split_frontmatter
    from src.vault_resolve import resolve_vault_arg
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import load_notes, resolve_note  # type: ignore[no-redef]
    from frontmatter import split_frontmatter  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]

_TAGS_LINE = re.compile(r"^tags:\s*(.*)$")
_BLOCK_ITEM = re.compile(r"^\s*-\s+(.*\S)\s*$")
_NO_MATCHES_HINT = "No matching notes found; do not infer or fabricate vault content."
_TOKEN = re.compile(r"\w+", re.UNICODE)
_BM25_K1 = 1.5
_BM25_B = 0.75
_DEFAULT_TOP_K = 5


@dataclass(frozen=True)
class SearchHit:
    """A single matching line within a note."""

    path: str
    line_number: int
    line: str


@dataclass(frozen=True)
class RankedHit:
    """The best matching line of a note, with its note-level BM25 score."""

    path: str
    line_number: int
    line: str
    score: float


def _tokens(text: str, *, case_sensitive: bool = False) -> list[str]:
    normalized = unicodedata.normalize("NFKD", text)
    plain = "".join(char for char in normalized if not unicodedata.combining(char))
    return _TOKEN.findall(plain if case_sensitive else plain.casefold())


def _frontmatter(content: str) -> str | None:
    """Return the YAML frontmatter block (between leading ``---`` fences), or None."""
    parts = split_frontmatter(content)
    return None if parts is None else parts[0]


def parse_tags(content: str) -> list[str]:
    """Extract frontmatter tags, supporting inline ``[a, b]`` and block ``- a``."""
    fm = _frontmatter(content)
    if fm is None:
        return []
    lines = fm.splitlines()
    for idx, line in enumerate(lines):
        match = _TAGS_LINE.match(line)
        if not match:
            continue
        rest = match.group(1).strip()
        if rest.startswith("[") and rest.endswith("]"):
            return [t.strip() for t in rest[1:-1].split(",") if t.strip()]
        if rest:
            return rest.split()
        tags: list[str] = []
        for follow in lines[idx + 1 :]:
            item = _BLOCK_ITEM.match(follow)
            if item:
                tags.append(item.group(1).strip())
            elif follow.strip() == "":
                continue
            else:
                break
        return tags
    return []


def search_notes(
    notes: dict[str, str],
    query: str,
    *,
    tag: str | None = None,
    case_sensitive: bool = False,
) -> list[SearchHit]:
    """Return hits for *query* across *notes*, sorted by path then line number."""
    if not query or not query.strip():
        raise ValueError("query must not be empty")
    needle = query if case_sensitive else query.lower()
    hits: list[SearchHit] = []
    for path in sorted(notes):
        content = notes[path]
        if tag is not None and tag not in parse_tags(content):
            continue
        for number, line in enumerate(content.splitlines(), start=1):
            haystack = line if case_sensitive else line.lower()
            if needle in haystack:
                hits.append(SearchHit(path, number, line.rstrip()))
    return hits


def rank_notes(
    notes: dict[str, str],
    query: str,
    *,
    tag: str | None = None,
    case_sensitive: bool = False,
    top_k: int = _DEFAULT_TOP_K,
) -> list[RankedHit]:
    """Rank matching notes with BM25 and return at most *top_k* note hits."""
    if not query or not query.strip():
        raise ValueError("query must not be empty")
    if top_k < 1:
        raise ValueError("top_k must be positive")
    terms = set(_tokens(query, case_sensitive=case_sensitive))
    if not terms:
        return []

    documents: list[tuple[str, str, Counter[str]]] = []
    for path in sorted(notes):
        content = notes[path]
        if not content.strip() or (
            content.startswith("---") and _frontmatter(content) is None
        ):
            continue
        if tag is not None and tag not in parse_tags(content):
            continue
        counts = Counter(_tokens(content, case_sensitive=case_sensitive))
        if counts:
            documents.append((path, content, counts))
    if not documents:
        return []

    count = len(documents)
    average_length = sum(sum(words.values()) for _, _, words in documents) / count
    frequency = {
        term: sum(term in words for _, _, words in documents) for term in terms
    }
    ranked: list[RankedHit] = []
    for path, content, words in documents:
        length_factor = 1 - _BM25_B + _BM25_B * sum(words.values()) / average_length
        score = 0.0
        for term in terms:
            occurrences = words[term]
            if not occurrences:
                continue
            inverse_frequency = math.log(
                1 + (count - frequency[term] + 0.5) / (frequency[term] + 0.5)
            )
            score += (
                inverse_frequency
                * occurrences
                * (_BM25_K1 + 1)
                / (occurrences + _BM25_K1 * length_factor)
            )
        if score <= 0:
            continue
        for number, line in enumerate(content.splitlines(), start=1):
            if terms.intersection(_tokens(line, case_sensitive=case_sensitive)):
                ranked.append(RankedHit(path, number, line.rstrip(), score))
                break
    return sorted(ranked, key=lambda hit: (-hit.score, hit.path))[:top_k]


def _load_searchable_notes(vault: Path, folder: str | None) -> dict[str, str]:
    """Load notes while omitting files that cannot be decoded or read."""
    try:
        return load_notes(vault, folder)
    except (OSError, UnicodeError):
        root = vault.resolve()
        base = resolve_note(vault, folder) if folder else root
        if not base.exists():
            return {}
        notes: dict[str, str] = {}
        for path in sorted(base.rglob("*.md")):
            try:
                relative = path.resolve().relative_to(root).as_posix()
                notes[relative] = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError, ValueError):
                continue
        return notes


def search_vault(
    vault: str | Path,
    query: str,
    *,
    tag: str | None = None,
    folder: str | None = None,
    case_sensitive: bool = False,
    ranked: bool = False,
    top_k: int = _DEFAULT_TOP_K,
) -> list[SearchHit] | list[RankedHit]:
    """Load notes under *vault* (optionally *folder*) and search them."""
    notes = _load_searchable_notes(Path(vault), folder)
    if ranked:
        return rank_notes(
            notes, query, tag=tag, case_sensitive=case_sensitive, top_k=top_k
        )
    return search_notes(notes, query, tag=tag, case_sensitive=case_sensitive)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Search Obsidian vault notes by content and/or tag."
    )
    parser.add_argument("query", help="Substring to search for.")
    parser.add_argument("--tag", default=None, help="Only notes carrying this tag.")
    parser.add_argument("--folder", default=None, help="Restrict to this subfolder.")
    parser.add_argument(
        "--ranked", action="store_true", help="Rank matching notes by BM25."
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=_DEFAULT_TOP_K,
        help="Ranked note limit (default: 5).",
    )
    parser.add_argument(
        "--case-sensitive",
        action="store_true",
        help="Match case exactly (default: case-insensitive).",
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root directory. Default: VAULT_ROOT, then the workspace descriptor.",
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit structured JSON results."
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        hits = search_vault(
            resolve_vault_arg(args.vault),
            args.query,
            tag=args.tag,
            folder=args.folder,
            case_sensitive=args.case_sensitive,
            ranked=args.ranked,
            top_k=args.top_k,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    if args.json:
        result = {
            "status": "ok" if hits else "no_matches",
            "hits": [asdict(hit) for hit in hits],
        }
        if not hits:
            result["hint"] = _NO_MATCHES_HINT
        print(json.dumps(result, ensure_ascii=False))
        return
    for hit in hits:
        print(f"{hit.path}:{hit.line_number}: {hit.line}")
    print(f"{len(hits)} match(es).", file=sys.stderr)
    if not hits:
        print(_NO_MATCHES_HINT, file=sys.stderr)


if __name__ == "__main__":
    main()
