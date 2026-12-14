"""Static quality gates for vault skill and agent contracts."""

from __future__ import annotations

from collections import Counter
import math
import re
from pathlib import Path
import unicodedata

import pytest
import yaml
from yaml.nodes import MappingNode, ScalarNode

REPO_ROOT = Path(__file__).parents[1]
SKILLS_DIR = REPO_ROOT / "vault" / "30_Skills" / "skills"
AGENTS_DIR = REPO_ROOT / "vault" / "30_Skills" / "agents"
LEARNED_RULES = REPO_ROOT / "vault" / "00_System" / "learned-rules.md"
MAX_SKILL_BYTES = 24_576
MAX_LEARNED_RULES_BYTES = 4_096
# Largest agent today is mentor.md at 7,370 bytes (measured 2026-12-04);
# 10,240 leaves about 39% headroom while still catching runaway growth.
MAX_AGENT_BYTES = 10_240
MAX_DESCRIPTION_CHARS = 1_024
MAX_NAME_LENGTH = 64
COLLISION_THRESHOLD = 0.70
MODULE_COMMAND = re.compile(
    r"\bpython3?\s+-m\s+src\.([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\b"
)
FBK_COMMAND = re.compile(r"(?<![\w-])fbk\s+([a-z][a-z0-9_]*)\b")
FLAG_PATTERN = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]*)")
FBK_ALIASES = {"route": "skill_router", "ci": "local_ci", "quota": "quota_status"}
UNIVERSAL_FLAGS = frozenset({"--help"})
MD_LINK = re.compile(r"(?<!!)\[[^\]\n]*\]\(([^)\s]+)\)")
WIKILINK = re.compile(r"\[\[([^\]\n|#]+)(?:#[^\]\n|]*)?(?:\|[^\]\n]*)?\]\]")
FENCE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
VAULT_DIR = REPO_ROOT / "vault"
TRUNCATION_TAILS = ("...", "\u2026", ",", ";", ":", " and", " or", " the", " of", " to")
TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
FORBIDDEN_UNICODE = frozenset(
    {
        "\u200b",
        "\u200c",
        "\u200d",
        "\u2060",
        "\ufeff",
        *(chr(code) for code in range(0x202A, 0x202F)),
        *(chr(code) for code in range(0x2066, 0x206A)),
    }
)

SKILL_FILES = tuple(sorted(SKILLS_DIR.glob("*/SKILL.md")))
AGENT_FILES = tuple(sorted(AGENTS_DIR.glob("*.md")))
HARVEST_FILES = tuple(
    sorted((REPO_ROOT / "vault" / "10_Specs" / "arquitectura").glob("*harvest*.md"))
)


def _relative(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _read_utf8(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        pytest.fail(
            f"{_relative(path)}: invalid UTF-8 at byte {error.start}; "
            f"fix: save {_relative(path)} as UTF-8",
            pytrace=False,
        )


def _frontmatter(path: Path) -> dict:
    text = _read_utf8(path)
    lines = text.splitlines()
    assert lines and lines[0] == "---", (
        f"{_relative(path)}: missing opening YAML delimiter; "
        f"fix: add --- as the first line of {_relative(path)}"
    )
    try:
        closing = lines.index("---", 1)
    except ValueError:
        pytest.fail(
            f"{_relative(path)}: missing closing YAML delimiter; "
            f"fix: add --- after the frontmatter in {_relative(path)}",
            pytrace=False,
        )

    source = "\n".join(lines[1:closing])
    try:
        node = yaml.compose(source, Loader=yaml.SafeLoader)
        data = yaml.safe_load(source)
    except yaml.YAMLError as error:
        pytest.fail(
            f"{_relative(path)}: invalid YAML frontmatter: {error}; "
            f"fix: correct the YAML fields in {_relative(path)}",
            pytrace=False,
        )

    assert isinstance(node, MappingNode) and isinstance(data, dict), (
        f"{_relative(path)}: frontmatter must be a YAML mapping; "
        f"fix: use key: value fields in {_relative(path)}"
    )
    seen: set[str] = set()
    for key_node, _ in node.value:
        assert isinstance(key_node, ScalarNode), (
            f"{_relative(path)}: frontmatter key is not a string; "
            f"fix: use plain text keys in {_relative(path)}"
        )
        key = key_node.value
        assert key not in seen, (
            f"{_relative(path)}: duplicate top-level key {key!r}; "
            f"fix: keep only one {key}: field in {_relative(path)}"
        )
        seen.add(key)
    return data


@pytest.mark.parametrize("path", SKILL_FILES + AGENT_FILES, ids=_relative)
def test_skill_and_agent_frontmatter(path: Path) -> None:
    data = _frontmatter(path)
    for field in ("name", "description"):
        value = data.get(field)
        assert isinstance(value, str) and value.strip(), (
            f"{_relative(path)}: missing or empty {field}; "
            f"fix: set a non-empty {field}: string in {_relative(path)}"
        )
    assert len(data["name"]) <= MAX_NAME_LENGTH, (
        f"{_relative(path)}: name exceeds {MAX_NAME_LENGTH} characters; "
        f"fix: shorten the name: field in {_relative(path)}"
    )


def test_skill_and_agent_files_exist() -> None:
    assert (
        SKILL_FILES
    ), f"No SKILL.md files found; fix: restore skill files under {_relative(SKILLS_DIR)}"
    assert (
        AGENT_FILES
    ), f"No agent files found; fix: restore .md files under {_relative(AGENTS_DIR)}"


@pytest.mark.parametrize("path", SKILL_FILES, ids=_relative)
def test_skill_byte_budget(path: Path) -> None:
    size = path.stat().st_size
    assert size <= MAX_SKILL_BYTES, (
        f"{_relative(path)}: {size} bytes exceeds {MAX_SKILL_BYTES}; "
        f"fix: shorten {_relative(path)} or move detail into a support file"
    )


@pytest.mark.parametrize("path", AGENT_FILES, ids=_relative)
def test_agent_byte_budget(path: Path) -> None:
    size = path.stat().st_size
    assert size <= MAX_AGENT_BYTES, (
        f"{_relative(path)}: {size} bytes exceeds {MAX_AGENT_BYTES}; "
        f"fix: shorten {_relative(path)} or move detail into a support file"
    )


def test_learned_rules_byte_budget() -> None:
    assert (
        LEARNED_RULES.is_file()
    ), f"Missing {_relative(LEARNED_RULES)}; fix: restore {_relative(LEARNED_RULES)}"
    size = LEARNED_RULES.stat().st_size
    assert size <= MAX_LEARNED_RULES_BYTES, (
        f"{_relative(LEARNED_RULES)}: {size} bytes exceeds "
        f"{MAX_LEARNED_RULES_BYTES}; fix: consolidate {_relative(LEARNED_RULES)}"
    )


@pytest.mark.parametrize("path", SKILL_FILES, ids=_relative)
def test_skill_module_references_exist(path: Path) -> None:
    for module in set(MODULE_COMMAND.findall(_read_utf8(path))):
        parts = module.split(".")
        module_path = REPO_ROOT / "src" / Path(*parts)
        assert (
            module_path.with_suffix(".py").is_file()
            or (module_path / "__init__.py").is_file()
        ), (
            f"{_relative(path)}: python -m src.{module} has no module; "
            f"fix: correct the src.{module} command in {_relative(path)} "
            f"or restore src/{'/'.join(parts)}.py"
        )


def _find_invisible_unicode(text: str) -> list[tuple[int, str]]:
    findings: list[tuple[int, str]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        for col, ch in enumerate(line):
            if ch in FORBIDDEN_UNICODE:
                if ch == "\ufeff" and line_no == 1 and col == 0:
                    continue
                findings.append((line_no, f"U+{ord(ch):04X}"))
    return findings


def _find_homoglyphs(text: str) -> list[tuple[int, str]]:
    """Flag words mixing Latin letters with Cyrillic or Greek letters."""
    findings: list[tuple[int, str]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        for word in re.findall(r"[^\W\d_]+", line):
            scripts = {
                unicodedata.name(ch, "").split(" ", 1)[0]
                for ch in word
                if ord(ch) > 0x7F or ch.isascii()
            }
            if "LATIN" in scripts and scripts & {"CYRILLIC", "GREEK"}:
                findings.append((line_no, word))
    return findings


@pytest.mark.parametrize(
    "path",
    SKILL_FILES + AGENT_FILES + HARVEST_FILES + (LEARNED_RULES,),
    ids=_relative,
)
def test_no_homoglyph_words(path: Path) -> None:
    findings = _find_homoglyphs(_read_utf8(path))
    assert not findings, (
        f"{_relative(path)}: mixed-script homoglyph word(s) "
        + ", ".join(f"line {line} ({word!r})" for line, word in findings)
        + f"; fix: retype those words with Latin letters in {_relative(path)}"
    )


def test_homoglyph_detector_flags_mixed_scripts_and_allows_spanish() -> None:
    assert _find_homoglyphs("pаypal safe\n") == [(1, "pаypal")]
    assert _find_homoglyphs("ok\nscоpe\n") == [(2, "scоpe")]
    assert _find_homoglyphs("\u03b1pply") == [(1, "\u03b1pply")]
    legit = "¿Qué pingüino señaló la acción? ¡Sí! Привет мир"
    assert _find_homoglyphs(legit) == []


@pytest.mark.parametrize(
    "path",
    SKILL_FILES + AGENT_FILES + HARVEST_FILES + (LEARNED_RULES,),
    ids=_relative,
)
def test_no_invisible_or_bidi_unicode(path: Path) -> None:
    findings = _find_invisible_unicode(_read_utf8(path))
    assert not findings, (
        f"{_relative(path)}: forbidden invisible/bidi Unicode at "
        + ", ".join(f"line {line} ({codepoint})" for line, codepoint in findings)
        + f"; fix: strip hidden zero-width and bidi control characters from {_relative(path)}"
    )


def test_invisible_unicode_detector_catches_zero_width_and_bidi() -> None:
    clean_with_bom = "\ufeff---\nname: ok\n---\nSafe content.\n"
    assert _find_invisible_unicode(clean_with_bom) == []

    poisoned = "safe line\nzero\u200bwidth\nbidi\u202eoverride\nmid\ufeffbom\n"
    assert _find_invisible_unicode(poisoned) == [
        (2, "U+200B"),
        (3, "U+202E"),
        (4, "U+FEFF"),
    ]


def _skill_collision_text(frontmatter: dict) -> str:
    """Build similarity text from name, description, and tags (excluding do_not_trigger)."""
    name = str(frontmatter.get("name", ""))
    description = str(frontmatter.get("description", ""))
    raw_tags = frontmatter.get("tags", [])
    if isinstance(raw_tags, list):
        tags = " ".join(str(tag) for tag in raw_tags)
    else:
        tags = str(raw_tags or "")
    return f"{name} {description} {tags}"


def _find_skill_collisions(
    skill_docs: dict[str, str], threshold: float = COLLISION_THRESHOLD
) -> list[tuple[str, str, float]]:
    tokenized = {
        name: TOKEN_PATTERN.findall(text.lower()) for name, text in skill_docs.items()
    }
    doc_count = len(tokenized)
    if doc_count < 2:
        return []

    doc_freq: Counter[str] = Counter()
    for tokens in tokenized.values():
        doc_freq.update(set(tokens))

    vectors: dict[str, dict[str, float]] = {}
    for name, tokens in tokenized.items():
        if not tokens:
            vectors[name] = {}
            continue
        term_counts = Counter(tokens)
        total_terms = len(tokens)
        vectors[name] = {
            term: (count / total_terms)
            * (math.log((doc_count + 1) / (doc_freq[term] + 1)) + 1.0)
            for term, count in term_counts.items()
        }

    collisions: list[tuple[str, str, float]] = []
    names = sorted(vectors)
    for idx, skill_a in enumerate(names):
        vec_a = vectors[skill_a]
        norm_a = math.sqrt(sum(weight * weight for weight in vec_a.values()))
        if norm_a == 0.0:
            continue
        for skill_b in names[idx + 1 :]:
            vec_b = vectors[skill_b]
            norm_b = math.sqrt(sum(weight * weight for weight in vec_b.values()))
            if norm_b == 0.0:
                continue
            dot = sum(weight * vec_b.get(term, 0.0) for term, weight in vec_a.items())
            score = dot / (norm_a * norm_b)
            if score >= threshold:
                collisions.append((skill_a, skill_b, score))
    return collisions


def test_no_skill_description_collisions() -> None:
    skill_docs: dict[str, str] = {}
    for path in SKILL_FILES:
        data = _frontmatter(path)
        name = str(data.get("name", path.parent.name))
        skill_docs[name] = _skill_collision_text(data)

    collisions = _find_skill_collisions(skill_docs, threshold=COLLISION_THRESHOLD)
    assert not collisions, (
        "Skill description collision(s) detected above "
        f"{COLLISION_THRESHOLD:.2f}: "
        + "; ".join(
            f"({skill_a}, {skill_b}) cosine={score:.4f}"
            for skill_a, skill_b, score in collisions
        )
        + "; fix: disambiguate descriptions or add `do_not_trigger` clauses"
    )


def test_skill_collision_detector_flags_near_duplicates_and_passes_distinct() -> None:
    near_dups = {
        "api-audit": _skill_collision_text(
            {
                "name": "api-audit",
                "description": (
                    "Audit HTTP REST API endpoints for OpenAPI schema compliance "
                    "and request validation errors."
                ),
                "tags": ["skill", "api", "openapi"],
            }
        ),
        "api-audit-v2": _skill_collision_text(
            {
                "name": "api-audit-v2",
                "description": (
                    "Audit HTTP REST API endpoints for OpenAPI schema compliance "
                    "and request validation issues."
                ),
                "tags": ["skill", "api", "openapi"],
            }
        ),
        "vault-backup": _skill_collision_text(
            {
                "name": "vault-backup",
                "description": (
                    "Create encrypted offline archives of local markdown notes "
                    "and verify checksum integrity."
                ),
                "tags": ["skill", "backup", "storage"],
            }
        ),
    }
    collisions = _find_skill_collisions(near_dups, threshold=COLLISION_THRESHOLD)
    assert len(collisions) == 1
    skill_a, skill_b, score = collisions[0]
    assert (skill_a, skill_b) == ("api-audit", "api-audit-v2")
    assert score >= COLLISION_THRESHOLD

    distinct = {
        "alpha-skill": _skill_collision_text(
            {
                "name": "alpha-skill",
                "description": "Design PostgreSQL database migrations and index tuning.",
                "tags": ["database", "postgres"],
                "do_not_trigger": [
                    "shared negative clause about kubernetes helm charts"
                ],
            }
        ),
        "beta-skill": _skill_collision_text(
            {
                "name": "beta-skill",
                "description": (
                    "Record browser accessibility traces and color contrast checks."
                ),
                "tags": ["browser", "a11y"],
                "do_not_trigger": [
                    "shared negative clause about kubernetes helm charts"
                ],
            }
        ),
    }
    assert _find_skill_collisions(distinct, threshold=COLLISION_THRESHOLD) == []


def _description_problems(description: str) -> list[str]:
    problems: list[str] = []
    text = description.strip()
    if not text.startswith(("Use ", "Úsalo ")):
        problems.append("must start with 'Use' (e.g. 'Use when ...')")
    if len(text) > MAX_DESCRIPTION_CHARS:
        problems.append(f"exceeds {MAX_DESCRIPTION_CHARS} characters")
    if text.endswith(TRUNCATION_TAILS):
        problems.append("looks truncated (ends mid-sentence or with an ellipsis)")
    return problems


def _do_not_trigger_problems(frontmatter: dict) -> list[str]:
    phrases = frontmatter.get("do_not_trigger")
    if (
        not isinstance(phrases, list)
        or not phrases
        or not all(isinstance(p, str) and p.strip() for p in phrases)
    ):
        return ["must declare `do_not_trigger` as a non-empty list of phrases"]
    return []


@pytest.mark.parametrize("path", SKILL_FILES, ids=_relative)
def test_skill_description_lint(path: Path) -> None:
    data = _frontmatter(path)
    problems = _description_problems(str(data["description"]))
    problems += _do_not_trigger_problems(data)
    assert not problems, (
        f"{_relative(path)}: description " + "; ".join(problems) + "; "
        f"fix: rewrite the description: field in {_relative(path)}"
    )


def test_description_lint_flags_bad_descriptions() -> None:
    assert _description_problems("Use when editing the CI pipeline.") == []
    assert _description_problems("Run lint and tests.") != []
    assert _description_problems("Use when editing the pipeline and...") != []
    assert _description_problems("Use when " + "x" * MAX_DESCRIPTION_CHARS) != []
    assert _do_not_trigger_problems({"do_not_trigger": ["review a diff"]}) == []
    assert _do_not_trigger_problems({"name": "no-field"}) != []
    assert _do_not_trigger_problems({"do_not_trigger": []}) != []
    assert _do_not_trigger_problems({"do_not_trigger": "review a diff"}) != []


def _bridge_flags(text: str) -> list[tuple[int, str, str]]:
    """Return (line, module, flag) for flags cited next to a bridge command."""
    cited: list[tuple[int, str, str]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        commands = [(m.end(), m.group(1)) for m in MODULE_COMMAND.finditer(line)] + [
            (m.end(), FBK_ALIASES.get(m[1], m[1])) for m in FBK_COMMAND.finditer(line)
        ]
        for end, module in commands:
            tail = line[end:].split("`", 1)[0]
            for flag in FLAG_PATTERN.findall(tail):
                cited.append((line_no, module, flag))
    return cited


def _module_declares_flag(module: str, flag: str) -> bool:
    module_path = REPO_ROOT / "src" / Path(*module.split("."))
    sources = [module_path.with_suffix(".py"), module_path / "__main__.py"]
    for source in sources:
        if source.is_file():
            body = source.read_text(encoding="utf-8")
            if f'"{flag}"' in body or f"'{flag}'" in body:
                return True
    return False


@pytest.mark.parametrize("path", SKILL_FILES, ids=_relative)
def test_skill_cited_flags_exist_in_module(path: Path) -> None:
    missing = [
        f"line {line} (src.{module} {flag})"
        for line, module, flag in _bridge_flags(_read_utf8(path))
        if flag not in UNIVERSAL_FLAGS and not _module_declares_flag(module, flag)
    ]
    assert not missing, (
        f"{_relative(path)}: flag(s) not found in the module argparse: "
        + ", ".join(missing)
        + f"; fix: correct the flag or the command in {_relative(path)}"
    )


def test_bridge_flag_extraction_and_check_catch_bad_flags() -> None:
    text = "run `python -m src.diff_guard --root x`\nthen `fbk ci --nope-flag`\n"
    assert _bridge_flags(text) == [
        (1, "diff_guard", "--root"),
        (2, "local_ci", "--nope-flag"),
    ]
    assert _module_declares_flag("diff_guard", "--root")
    assert not _module_declares_flag("local_ci", "--nope-flag")
    assert not _module_declares_flag("no_such_module", "--root")


def _broken_links(path: Path, text: str, notes: set[str]) -> list[str]:
    broken: list[str] = []
    prose = FENCE.sub("", text)
    for target in MD_LINK.findall(prose):
        if re.match(r"[a-z][a-z0-9+.-]*:|#", target, re.IGNORECASE):
            continue
        resolved = (path.parent / target.split("#", 1)[0]).resolve()
        if not resolved.exists():
            broken.append(target)
    for name in WIKILINK.findall(prose):
        stem = name.strip().removesuffix(".md").replace("\\", "/")
        if stem not in notes and stem.rsplit("/", 1)[-1] not in notes:
            broken.append(f"[[{name}]]")
    return broken


def _vault_note_names() -> set[str]:
    names: set[str] = set()
    for note in VAULT_DIR.rglob("*.md"):
        names.add(note.stem)
        names.add(note.relative_to(VAULT_DIR).with_suffix("").as_posix())
    return names


@pytest.mark.parametrize("path", SKILL_FILES, ids=_relative)
def test_skill_links_resolve(path: Path) -> None:
    broken = _broken_links(path, _read_utf8(path), _vault_note_names())
    assert not broken, (
        f"{_relative(path)}: unresolved link(s) " + ", ".join(broken) + "; "
        f"fix: correct or remove those links in {_relative(path)}"
    )


def test_link_checker_flags_missing_targets(tmp_path: Path) -> None:
    (tmp_path / "real.md").write_text("x", encoding="utf-8")
    skill = tmp_path / "SKILL.md"
    text = "[ok](real.md) [bad](gone.md) [web](https://a.b) [[Known]] [[Ghost]]\n"
    assert _broken_links(skill, text, {"Known"}) == ["gone.md", "[[Ghost]]"]
    assert _broken_links(skill, "`[x](gone.md)` and [a](#sec)", {"Known"}) == []
