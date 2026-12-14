"""Edge cases of the single shared frontmatter parser (skylos IP-4a)."""

from __future__ import annotations

from src.frontmatter import parse_frontmatter, split_frontmatter
from src.frontmatter_schema import parse_frontmatter as parse_yaml
from src.skills_install import _parse_frontmatter as install_parse
from src.vault_graph import parse_frontmatter as graph_parse


def test_no_frontmatter():
    assert parse_frontmatter("# Title\n") == ({}, "# Title\n")
    assert split_frontmatter("# Title\n") is None
    assert parse_frontmatter("") == ({}, "")


def test_unterminated_block_is_not_frontmatter():
    assert split_frontmatter("---\nname: x\nbody") is None


def test_empty_frontmatter():
    assert parse_frontmatter("---\n---\nbody\n") == ({}, "body")
    assert graph_parse("---\n---\n") == {"title": None, "type": None, "tags": []}


def test_crlf():
    text = "---\r\nname: x\r\ntags: [a, b]\r\n---\r\nbody\r\n"
    data, body = parse_frontmatter(text)
    assert data == {"name": "x", "tags": ["a", "b"]}
    assert body == "body"
    assert install_parse(text) == {"name": "x", "tags": "[a, b]"}
    assert parse_yaml(text)[0] == {"name": "x", "tags": ["a", "b"]}


def test_bom_is_not_recognised():
    """Preserved behaviour: every pre-unification parser rejected a BOM."""
    assert split_frontmatter("﻿---\nname: x\n---\n") is None
    assert parse_yaml("﻿---\nname: x\n---\n") == (None, None)


def test_lists_inline_and_block():
    text = "---\ninline: [a, 'b c']\nblock:\n  - one\n  - \"two\"\n---\n"
    data, _ = parse_frontmatter(text)
    assert data == {"inline": ["a", "b c"], "block": ["one", "two"]}


def test_quotes_and_multiline():
    text = "---\nname: 'x'\ndesc: >\n  folded\n  text\nlit: |\n  a\n  b\n---\n"
    data, _ = parse_frontmatter(text)
    assert data == {"name": "x", "desc": "folded text", "lit": "a\nb"}


def test_raw_mode_keeps_values_verbatim():
    text = "---\nname: 'x'\ndesc: >\n  folded\n# c: d\n---\n"
    data, _ = parse_frontmatter(text, raw=True)
    assert data == {"name": "'x'", "desc": ">", "# c": "d"}


def test_horizontal_rule_in_body_not_in_value():
    data, body = parse_frontmatter("---\nname: a --- b\n---\nafter\n")
    assert data == {"name": "a --- b"}
    assert body == "after"
