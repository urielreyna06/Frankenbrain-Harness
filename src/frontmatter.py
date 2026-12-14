"""Single frontmatter parser shared by every ``src/`` reader (skylos IP-4a).

One fence rule and one lenient stdlib key/value parser replace the four
hand-written copies that used to live in ``skill_router``, ``skills_install``,
``vault_graph`` and ``vault_search``. ``frontmatter_schema`` keeps ``yaml``
(strict, to report parse errors) but takes its block from :func:`split_frontmatter`.

Fence rule: the first line must be ``---`` (surrounding whitespace ignored) and
the block ends at the next such line. A UTF-8 BOM is not recognised (same as
before the unification).
"""

from __future__ import annotations

from typing import Any


def split_frontmatter(text: str) -> tuple[str, str] | None:
    """Return ``(block, body)`` for a leading ``---`` fenced block, else ``None``."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1 :])
    return None


def strip_quotes(value: str) -> str:
    """Remove one matching pair of surrounding quotes."""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _parse_inline_list(raw: str) -> list[str]:
    inner = raw.strip()[1:-1].strip()
    if not inner:
        return []
    items: list[str] = []
    buf: list[str] = []
    in_quote: str | None = None
    for ch in inner:
        if in_quote:
            if ch == in_quote:
                in_quote = None
            else:
                buf.append(ch)
        elif ch in {"'", '"'}:
            in_quote = ch
        elif ch == ",":
            item = strip_quotes("".join(buf).strip())
            if item:
                items.append(item)
            buf = []
        else:
            buf.append(ch)
    last = strip_quotes("".join(buf).strip())
    if last:
        items.append(last)
    return items


def _parse_raw(fm_lines: list[str]) -> dict[str, Any]:
    """Top-level ``key: value`` lines only; values kept verbatim (stripped)."""
    out: dict[str, Any] = {}
    for line in fm_lines:
        if line.startswith((" ", "\t")) or ":" not in line:
            continue
        key, value = line.split(":", 1)
        out[key.strip()] = value.strip()
    return out


def parse_frontmatter(content: str, *, raw: bool = False) -> tuple[dict[str, Any], str]:
    """Parse leading frontmatter into ``(data, body)``; ``({}, content)`` if none.

    Default mode handles scalars (quotes stripped, indented continuation lines
    folded), inline lists ``[a, b]``, block lists (``- item``) and folded or
    literal multiline strings (``>``, ``|``).

    ``raw=True`` keeps only top-level ``key: value`` lines with the value
    verbatim (quotes and ``>``/``|`` markers kept, no lists, no comment
    skipping). ``skills_install`` and ``vault_graph`` rely on that shape.
    """
    parts = split_frontmatter(content)
    if parts is None:
        return {}, content
    block, body = parts
    fm_lines = block.splitlines()
    if raw:
        return _parse_raw(fm_lines), body

    data: dict[str, Any] = {}
    i = 0
    while i < len(fm_lines):
        line = fm_lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if ":" not in line or line[0].isspace():
            i += 1
            continue

        key, _, rest = line.partition(":")
        key = key.strip()
        val = rest.strip()

        if val in {">", "|", ">-", "|-"}:
            block_lines: list[str] = []
            i += 1
            while i < len(fm_lines):
                nxt = fm_lines[i]
                if nxt and not nxt[0].isspace():
                    break
                block_lines.append(nxt.strip())
                i += 1
            joiner = "\n" if val.startswith("|") else " "
            data[key] = joiner.join(part for part in block_lines if part).strip()
            continue

        if val.startswith("[") and val.endswith("]"):
            data[key] = _parse_inline_list(val)
            i += 1
            continue

        if val == "":
            items: list[str] = []
            i += 1
            while i < len(fm_lines):
                nxt = fm_lines[i]
                nxt_strip = nxt.strip()
                if not nxt_strip:
                    i += 1
                    continue
                if not nxt[0].isspace():
                    break
                if nxt_strip.startswith("- "):
                    items.append(strip_quotes(nxt_strip[2:].strip()))
                elif nxt_strip.startswith("-"):
                    item = strip_quotes(nxt_strip[1:].strip())
                    if item:
                        items.append(item)
                i += 1
            data[key] = items
            continue

        # Scalar value (possibly wrapped onto indented continuation lines)
        parts_ = [strip_quotes(val)]
        i += 1
        while i < len(fm_lines):
            nxt = fm_lines[i]
            if not nxt or not nxt[0].isspace() or nxt.lstrip().startswith("- "):
                break
            parts_.append(nxt.strip())
            i += 1
        data[key] = " ".join(parts_).strip()

    return data, body
