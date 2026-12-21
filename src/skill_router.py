"""Local, zero-token skill router inspired by Jev's 3-band decision policy.

Scans ``<vault>/30_Skills/skills/*/SKILL.md`` (read-only), scores skills
against a user prompt + optional workspace/file context using field-weighted
BM25, context boosts, and hard ``DO NOT trigger`` vetoes, and emits a
deterministic 3-band routing decision:

- ``HIGH_CONFIDENCE``: clear winner above threshold and margin (not vetoed).
- ``AMBIGUOUS``: plausible candidates above low threshold; returns shortlist.
- ``NO_MATCH``: below low threshold; loads zero skills to save tokens.

Standard library only for minimal startup latency and RAM footprint.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import math
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

try:
    from src.frontmatter import parse_frontmatter, strip_quotes
except ImportError:  # pragma: no cover - direct-invocation fallback
    from frontmatter import parse_frontmatter, strip_quotes  # type: ignore[no-redef]

# Decision band constants
HIGH_CONFIDENCE = "HIGH_CONFIDENCE"
AMBIGUOUS = "AMBIGUOUS"
NO_MATCH = "NO_MATCH"

# Default thresholds (configurable)
DEFAULT_HIGH_THRESHOLD = 0.65
DEFAULT_LOW_THRESHOLD = 0.30
DEFAULT_MIN_MARGIN = 0.15
DEFAULT_TOP_K = 3

# BM25 parameters and field weights
BM25_K1 = 1.5
BM25_B = 0.75
WEIGHT_NAME = 3.0
WEIGHT_TAGS = 2.0
WEIGHT_DESCRIPTION = 1.0
SCORE_CALIBRATION_K = 4.2
VETO_PENALTY_FACTOR = 0.15

# Shallow --cwd scan limits
CWD_MAX_DEPTH = 2
CWD_MAX_ENTRIES = 200
CWD_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
    }
)

# Spanish + English stopwords (accent-stripped, lowercase)
STOPWORDS = frozenset(
    {
        # English
        "a",
        "about",
        "after",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "being",
        "between",
        "both",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "doing",
        "done",
        "each",
        "few",
        "for",
        "from",
        "get",
        "got",
        "had",
        "has",
        "have",
        "having",
        "he",
        "hello",
        "her",
        "here",
        "hey",
        "hi",
        "him",
        "his",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "make",
        "many",
        "may",
        "me",
        "more",
        "most",
        "must",
        "my",
        "need",
        "no",
        "nor",
        "not",
        "now",
        "of",
        "off",
        "on",
        "once",
        "one",
        "only",
        "or",
        "other",
        "our",
        "out",
        "over",
        "own",
        "please",
        "run",
        "same",
        "she",
        "should",
        "so",
        "some",
        "such",
        "than",
        "thanks",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "too",
        "under",
        "until",
        "up",
        "use",
        "used",
        "using",
        "very",
        "want",
        "was",
        "we",
        "were",
        "what",
        "when",
        "whenever",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "without",
        "would",
        "you",
        "your",
        # Spanish
        "al",
        "algo",
        "algun",
        "alguna",
        "algunas",
        "algunos",
        "ante",
        "aqui",
        "asi",
        "aun",
        "bien",
        "buenas",
        "buenos",
        "cada",
        "como",
        "con",
        "contra",
        "cual",
        "cuando",
        "de",
        "del",
        "desde",
        "dia",
        "dias",
        "donde",
        "el",
        "ella",
        "ellas",
        "ellos",
        "en",
        "entre",
        "era",
        "eres",
        "es",
        "esa",
        "esas",
        "ese",
        "eso",
        "esos",
        "esta",
        "estamos",
        "estan",
        "estar",
        "estas",
        "este",
        "esto",
        "estos",
        "estoy",
        "fue",
        "gracias",
        "hace",
        "hacer",
        "hacia",
        "hasta",
        "hay",
        "hola",
        "hoy",
        "la",
        "las",
        "le",
        "les",
        "lo",
        "los",
        "mas",
        "me",
        "mi",
        "mis",
        "mucho",
        "muy",
        "nada",
        "ni",
        "nos",
        "nuestro",
        "o",
        "otra",
        "otro",
        "para",
        "pero",
        "poco",
        "por",
        "porfa",
        "porque",
        "puede",
        "puedo",
        "que",
        "quien",
        "quiero",
        "se",
        "sea",
        "segun",
        "ser",
        "si",
        "siempre",
        "sin",
        "sobre",
        "solo",
        "somos",
        "son",
        "soy",
        "su",
        "sus",
        "tal",
        "tambien",
        "te",
        "tenemos",
        "tener",
        "tengo",
        "ti",
        "tiene",
        "todo",
        "todos",
        "tu",
        "tus",
        "un",
        "una",
        "unas",
        "uno",
        "unos",
        "usa",
        "usar",
        "va",
        "vamos",
        "ver",
        "y",
        "ya",
        "yo",
    }
)

# Context inference rules: (matcher_fn, inferred_tags)
_UI_EXTS = frozenset(
    {".tsx", ".jsx", ".css", ".scss", ".sass", ".vue", ".svelte", ".html"}
)
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_VETO_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s+)?(?:\*\*)?(?:do\s+not\s+trigger|do\s+not\s+use|not\s+for)\b[:\s-]*(.+)$",
    re.IGNORECASE,
)
_VETO_HEADING_RE = re.compile(
    r"^#{1,6}\s+(?:do\s+not\s+(?:trigger|use)|when\s+not\s+to\s+use|anti-?triggers?)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SkillRecord:
    """Parsed metadata and lexical representation of one SKILL.md."""

    name: str
    description: str
    tags: tuple[str, ...] = ()
    do_not_trigger: tuple[str, ...] = ()
    file_globs: tuple[str, ...] = ()
    path: str = ""
    name_tokens: tuple[str, ...] = ()
    tag_tokens: tuple[str, ...] = ()
    desc_tokens: tuple[str, ...] = ()
    veto_tokens: tuple[frozenset[str], ...] = ()
    content_sha256: str = ""


@dataclass(frozen=True)
class CandidateScore:
    """Scored candidate skill."""

    name: str
    score: float
    lexical_score: float
    context_boost: float
    vetoed: bool
    veto_reasons: tuple[str, ...] = ()
    matched_tokens: tuple[str, ...] = ()
    path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "score": round(self.score, 4),
            "lexical_score": round(self.lexical_score, 4),
            "context_boost": round(self.context_boost, 4),
            "vetoed": self.vetoed,
            "veto_reasons": list(self.veto_reasons),
            "matched_tokens": list(self.matched_tokens),
            "path": self.path,
        }


@dataclass(frozen=True)
class RouteResult:
    """Output of a single routing decision."""

    decision: str
    selected: tuple[str, ...]
    candidates: tuple[CandidateScore, ...]
    margin: float
    elapsed_ms: float
    skills_scanned: int
    decision_reason: str = ""
    catalog_fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "decision_reason": self.decision_reason,
            "selected": list(self.selected),
            "candidates": [c.to_dict() for c in self.candidates],
            "margin": round(self.margin, 4),
            "elapsed_ms": round(self.elapsed_ms, 3),
            "skills_scanned": self.skills_scanned,
            "catalog_fingerprint": self.catalog_fingerprint,
        }


@dataclass(frozen=True)
class RouterConfig:
    """Configurable thresholds for the 3-band decision policy."""

    high_threshold: float = DEFAULT_HIGH_THRESHOLD
    low_threshold: float = DEFAULT_LOW_THRESHOLD
    min_margin: float = DEFAULT_MIN_MARGIN
    top_k: int = DEFAULT_TOP_K

    def __post_init__(self) -> None:
        if not (
            math.isfinite(self.low_threshold)
            and math.isfinite(self.high_threshold)
            and 0.0 <= self.low_threshold < self.high_threshold <= 1.0
        ):
            raise ValueError(
                "Invalid thresholds: require 0.0 <= low_threshold < high_threshold <= 1.0 "
                f"(got low_threshold={self.low_threshold}, high_threshold={self.high_threshold})"
            )
        if not (math.isfinite(self.min_margin) and self.min_margin >= 0.0):
            raise ValueError(
                f"Invalid min_margin: require finite min_margin >= 0.0 (got {self.min_margin})"
            )
        if (
            isinstance(self.top_k, bool)
            or not isinstance(self.top_k, int)
            or self.top_k < 1
        ):
            raise ValueError(
                f"Invalid top_k: require integer top_k >= 1 (got {self.top_k!r})"
            )


def normalize_text(text: str) -> str:
    """Lowercase and strip accents/diacritics."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _singularize(token: str) -> str:
    """Conservative plural trimming for English/Spanish lexical alignment."""
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if (
        len(token) > 4
        and token.endswith("s")
        and not token.endswith(("ss", "us", "is"))
    ):
        return token[:-1]
    return token


# Conservative Spanish inflection/derivation normalization (D114).
# Applied symmetrically to prompts and skill fields inside tokenize().
_SPANISH_ENCLITICS: tuple[str, ...] = ("las", "los", "les", "la", "lo", "le", "se")
_SPANISH_ENCLITIC_VERB_BASES: tuple[str, ...] = ("ando", "iendo", "ar", "er", "ir")
_SPANISH_ENCLITIC_PROTECTED = frozenset(
    {"paralelo", "paralelos", "paralela", "paralelas"}
)
# These English words resemble Spanish suffixes or enclitic verb forms.
_ES_STEM_PROTECTED = frozenset(
    {
        "container",
        "containers",
        "broker",
        "broken",
        "engineer",
        "linear",
        "objection",
        "objections",
        "production",
        "proper",
        "propia",
        "converse",
        "universe",
        "disperse",
        "traverse",
        "extra",
        "extraer",
        "listen",
        "flower",
        "station",
        "passion",
        "player",
        "golden",
        "number",
    }
)
_SPANISH_IA_NOUN_ENDINGS: tuple[str, ...] = ("or", "er", "nc", "ar", "og", "tr")

# Longest-first Spanish suffixes paired with minimum surviving stem length.
# Minimum stem >= 4 prevents short collisions like "colas"/"colar" and "casa"/"caso".
# Deliberately conservative: bare imperatives (revisa/compara) do not become
# infinitives, -mente adverbs are not stemmed, and -ción after c (ejecución)
# may differ from the corresponding verb stem.
_SPANISH_SUFFIXES: tuple[tuple[str, int], ...] = (
    # Derivational noun suffixes
    ("aciones", 4),
    ("iciones", 4),
    ("acion", 4),
    ("icion", 4),
    ("encias", 4),
    ("ancias", 4),
    ("encia", 4),
    ("ancia", 4),
    ("iones", 4),
    ("ion", 4),
    # Verb gerunds and participles
    ("iendo", 4),
    ("ando", 4),
    ("ados", 4),
    ("adas", 4),
    ("idos", 4),
    ("idas", 4),
    ("ado", 4),
    ("ada", 4),
    ("ido", 4),
    ("ida", 4),
    # Verb conjugations
    ("amos", 4),
    ("emos", 4),
    ("imos", 4),
    ("aban", 4),
    ("abas", 4),
    ("aba", 4),
    ("ian", 4),
    ("ias", 4),
    ("ia", 4),
    # Infinitives
    ("ar", 4),
    ("er", 4),
    ("ir", 4),
    # Present verb endings with explicit conjugation markers
    ("an", 4),
    ("en", 4),
)

# Three ES<->EN canonical cognate entries for bilingual routing.
# Kept deliberately small to avoid cross-skill hijack (e.g., mapping revis->review
# would boost telemetry-review by name weight on unrelated review prompts).
_BILINGUAL_SYNONYMS: dict[str, str] = {
    # Investigation is a general task across incident and security skills.
    "investigat": "investig",
    # Parallel is an ordinary ES-EN cognate, independent of the task domain.
    "paralelo": "parallel",
    # Specialist is an ordinary ES-EN professional role noun.
    "especialista": "specialist",
}


def _strip_spanish_enclitic(token: str, raw_token: str) -> tuple[str, bool]:
    """Strip a trailing Spanish enclitic pronoun attached to a verb form."""
    if token in _SPANISH_ENCLITIC_PROTECTED:
        return token, False
    for enclitic in _SPANISH_ENCLITICS:
        if not token.endswith(enclitic):
            continue
        base = token[: -len(enclitic)]
        for verb_base in _SPANISH_ENCLITIC_VERB_BASES:
            if base.endswith(verb_base) and len(base) - len(verb_base) >= 4:
                return base, False
        # Accented verb stem is required for imperative + enclitic. The raw
        # token still has its accent here (e.g. revísalo, compáralas).
        has_accented_stem = any(ch in "áéíóú" for ch in raw_token[: -len(enclitic)])
        if (
            has_accented_stem
            and enclitic in ("la", "las", "lo", "los")
            and base.endswith("a")
            and len(base) - 1 >= 4
        ):
            return base[:-1], True
        if (
            has_accented_stem
            and enclitic in ("la", "las", "lo", "los")
            and base.endswith("e")
            and len(base) - 1 >= 5
        ):
            return base[:-1], True
    return token, False


def _stem_spanish(token: str, raw_token: str | None = None) -> str:
    """Conservatively reduce Spanish inflections to a shared lexical stem."""
    if token in _ES_STEM_PROTECTED:
        return token
    # Preserve English -ies -> -y singularization before Spanish -es rules
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"

    tok, is_imperative = _strip_spanish_enclitic(token, raw_token or token)
    if is_imperative:
        return tok
    for suffix, min_stem in _SPANISH_SUFFIXES:
        if tok.endswith(suffix) and len(tok) - len(suffix) >= min_stem:
            stem = tok[: -len(suffix)]
            if suffix in ("ia", "ias", "ian") and stem.endswith(
                _SPANISH_IA_NOUN_ENDINGS
            ):
                continue
            return stem

    if tok.endswith("es") and len(tok) - 2 >= 4 and tok[-3] in "rlnz":
        return tok[:-2]

    # Plural -ones when root before -iones is short (e.g. opciones -> opcion)
    if tok.endswith("ones") and len(tok) >= 6:
        return tok[:-2]
    return tok


def _normalize_token(token: str, raw_token: str | None = None) -> str:
    """Apply conservative Spanish/English stemming and minimal bilingual mapping."""
    stemmed = _stem_spanish(token, raw_token)
    if stemmed == token:
        singular = _singularize(token)
        if singular != token:
            stemmed = _stem_spanish(singular)
    return _BILINGUAL_SYNONYMS.get(stemmed, stemmed)


def tokenize(text: str, *, remove_stopwords: bool = True) -> list[str]:
    """Tokenize text into normalized, stopword-filtered terms."""
    raw_tokens = re.findall(r"[^\W_]+", text.lower(), re.UNICODE)
    tokens: list[str] = []
    for raw_token in raw_tokens:
        tok = normalize_text(raw_token)
        if len(tok) < 2:
            continue
        if remove_stopwords and tok in STOPWORDS:
            continue
        stem = _normalize_token(tok, raw_token)
        if remove_stopwords and stem in STOPWORDS:
            continue
        tokens.append(stem)
    return tokens


def _clean_veto_phrase(raw: str) -> list[str]:
    """Clean markdown decorations and split long veto lines into clauses."""
    cleaned = re.sub(r"`([^`]+)`", r"\1", raw)
    cleaned = cleaned.replace("**", "").replace("__", "").strip(" .:-")
    # Drop trailing redirect advice like ": use `ci-verification`"
    cleaned = re.split(
        r":\s*use\b|;\s*use\b", cleaned, maxsplit=1, flags=re.IGNORECASE
    )[0]
    cleaned = cleaned.strip(" .:-")
    if not cleaned:
        return []
    # Split on clear clause separators when a line lists multiple prohibitions
    clauses = re.split(
        r"\s*;\s*|\s+\bor\b\s+|\s+\bo\b\s+", cleaned, flags=re.IGNORECASE
    )
    result = [c.strip(" .:-") for c in clauses if len(c.strip(" .:-")) >= 3]
    return result or [cleaned]


def extract_body_vetoes(body: str) -> list[str]:
    """Extract ``DO NOT trigger`` / ``Do not use`` phrases from markdown body."""
    vetoes: list[str] = []
    in_veto_section = False

    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            in_veto_section = bool(_VETO_HEADING_RE.match(stripped))
            continue

        match = _VETO_LINE_RE.match(line)
        if match:
            vetoes.extend(_clean_veto_phrase(match.group(1)))
            continue

        if in_veto_section and (stripped.startswith("- ") or stripped.startswith("* ")):
            vetoes.extend(_clean_veto_phrase(stripped[2:]))

    return vetoes


def _as_str_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        stripped = value.strip()
        return (stripped,) if stripped else ()
    if isinstance(value, (list, tuple)):
        return tuple(str(v).strip() for v in value if str(v).strip())
    return ()


def resolve_default_vault(explicit: str | None = None) -> Path:
    """Resolve vault path via --vault, VAULT_ROOT, workspace descriptor, or repo/vault."""
    if explicit:
        return Path(explicit).expanduser()

    env_vault = os.environ.get("VAULT_ROOT")
    if env_vault:
        return Path(env_vault).expanduser()

    repo_root = Path(__file__).resolve().parent.parent
    descriptor = repo_root / ".frankenbrain" / "frankenbrain-workspace.yaml"
    if descriptor.is_file():
        try:
            text = descriptor.read_text(encoding="utf-8")
            in_vault_block = False
            for line in text.splitlines():
                stripped = line.strip()
                if stripped == "vault:":
                    in_vault_block = True
                    continue
                if in_vault_block:
                    if line and not line[0].isspace():
                        break
                    if stripped.startswith("local_path:"):
                        rel = strip_quotes(stripped.partition(":")[2])
                        if rel:
                            candidate = Path(rel)
                            return (
                                candidate
                                if candidate.is_absolute()
                                else repo_root / candidate
                            )
        except OSError:
            pass

    return repo_root / "vault"


def compute_catalog_fingerprint(catalog: Sequence[SkillRecord]) -> str:
    """Return first 12 hex chars of SHA-256 over sorted skill paths + contents."""
    hasher = hashlib.sha256()
    for skill in sorted(catalog, key=lambda s: (s.path.replace("\\", "/"), s.name)):
        norm_path = skill.path.replace("\\", "/")
        hasher.update(norm_path.encode("utf-8"))
        hasher.update(b"\x00")
        if skill.content_sha256:
            hasher.update(skill.content_sha256.encode("ascii"))
        else:
            fallback = "\x1f".join(
                (
                    skill.name,
                    skill.description,
                    ",".join(skill.tags),
                    ",".join(skill.do_not_trigger),
                    ",".join(skill.file_globs),
                )
            )
            hasher.update(fallback.encode("utf-8"))
        hasher.update(b"\n")
    return hasher.hexdigest()[:12]


def load_skill_catalog(vault_path: Path) -> list[SkillRecord]:
    """Scan ``<vault>/30_Skills/skills/*/SKILL.md`` and return parsed SkillRecords."""
    skills_dir = vault_path / "30_Skills" / "skills"
    if not skills_dir.is_dir():
        return []

    records: list[SkillRecord] = []
    for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
        try:
            raw_bytes = skill_md.read_bytes()
        except OSError:
            continue

        content_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        content = raw_bytes.decode("utf-8", errors="replace")

        fm, body = parse_frontmatter(content)
        name = str(fm.get("name") or skill_md.parent.name).strip()
        description = str(fm.get("description") or "").strip()
        tags = _as_str_tuple(fm.get("tags"))
        fm_vetoes = _as_str_tuple(fm.get("do_not_trigger"))
        body_vetoes = tuple(extract_body_vetoes(body))
        # Deduplicate preserving order
        seen_v: set[str] = set()
        combined_vetoes: list[str] = []
        for phrase in (*fm_vetoes, *body_vetoes):
            key = normalize_text(phrase)
            if key and key not in seen_v:
                seen_v.add(key)
                combined_vetoes.append(phrase)

        file_globs = _as_str_tuple(fm.get("file_globs"))

        records.append(
            SkillRecord(
                name=name,
                description=description,
                tags=tags,
                do_not_trigger=tuple(combined_vetoes),
                file_globs=file_globs,
                path=str(skill_md),
                name_tokens=tuple(tokenize(name)),
                tag_tokens=tuple(tokenize(" ".join(tags))),
                desc_tokens=tuple(tokenize(description)),
                veto_tokens=tuple(
                    frozenset(tokenize(normalize_text(phrase).strip()))
                    for phrase in combined_vetoes
                ),
                content_sha256=content_sha256,
            )
        )

    return records


def _shallow_scan_cwd(cwd: Path) -> list[str]:
    """Collect relative file/dir paths up to depth 2, skipping noisy directories."""
    if not cwd.is_dir():
        return []

    collected: list[str] = []
    queue: list[tuple[Path, str, int]] = [(cwd, "", 0)]
    while queue and len(collected) < CWD_MAX_ENTRIES:
        current, rel_prefix, depth = queue.pop(0)
        try:
            with os.scandir(current) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue

        for entry in entries:
            if len(collected) >= CWD_MAX_ENTRIES:
                break
            name = entry.name
            if name in CWD_SKIP_DIRS:
                continue
            rel = f"{rel_prefix}/{name}" if rel_prefix else name
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                collected.append(rel + "/")
                if depth + 1 < CWD_MAX_DEPTH:
                    queue.append((Path(entry.path), rel, depth + 1))
            else:
                collected.append(rel)

    return collected


def infer_context_tags(paths: Sequence[str]) -> set[str]:
    """Infer domain tags from touched file paths or shallow workspace entries."""
    inferred: set[str] = set()
    for raw_path in paths:
        norm = raw_path.replace("\\", "/").strip().lower()
        if not norm:
            continue
        ext = os.path.splitext(norm)[1]
        parts = set(norm.split("/"))
        base = os.path.basename(norm)

        if ext in _UI_EXTS or "components" in parts or "styles" in parts:
            inferred.update(
                {"ui", "frontend", "react", "css", "design", "browser", "playwright"}
            )
        if (
            "tests" in parts
            or "test" in parts
            or base.startswith("test_")
            or ".test." in base
            or ".spec." in base
            or base.endswith("_test.py")
        ):
            inferred.update(
                {"testing", "test", "pytest", "regression", "qa", "verification"}
            )
        if (
            "vault" in parts
            or "00_system" in parts
            or "10_specs" in parts
            or "20_checkpoints" in parts
            or "30_skills" in parts
        ):
            inferred.update(
                {"vault", "obsidian", "metadata", "bridges", "checkpoint", "audit"}
            )
        if (
            ".github" in parts
            or "workflows" in parts
            or base in {"dockerfile", ".gitlab-ci.yml"}
        ):
            inferred.update({"ci", "cd", "github", "action", "pipeline", "workflow"})
        if (
            "api" in parts
            or "routes" in parts
            or "openapi" in base
            or "swagger" in base
        ):
            inferred.update({"api", "openapi", "http", "backend", "rest"})

    return inferred


def _matches_file_globs(globs: Sequence[str], paths: Sequence[str]) -> bool:
    if not globs or not paths:
        return False
    for raw_path in paths:
        norm = raw_path.replace("\\", "/").strip()
        base = os.path.basename(norm)
        for pattern in globs:
            pat = pattern.replace("\\", "/").strip()
            if fnmatch.fnmatch(norm, pat) or fnmatch.fnmatch(base, pat):
                return True
    return False


def check_vetoes(
    skill: SkillRecord, prompt: str, prompt_tokens: set[str]
) -> tuple[str, ...]:
    """Return any veto phrases from *skill* that match *prompt*."""
    if not skill.do_not_trigger:
        return ()

    norm_prompt = normalize_text(prompt)
    matched: list[str] = []
    for index, phrase in enumerate(skill.do_not_trigger):
        norm_phrase = normalize_text(phrase).strip()
        if not norm_phrase:
            continue

        # Direct substring match for multi-char phrases
        if len(norm_phrase) >= 4 and norm_phrase in norm_prompt:
            matched.append(phrase)
            continue

        # Token overlap match
        veto_tokens = (
            skill.veto_tokens[index]
            if index < len(skill.veto_tokens)
            else frozenset(tokenize(norm_phrase))
        )
        if not veto_tokens:
            continue
        overlap = veto_tokens & prompt_tokens
        if len(veto_tokens) == 1 and overlap:
            matched.append(phrase)
        elif len(veto_tokens) >= 2:
            coverage = len(overlap) / len(veto_tokens)
            if len(overlap) >= 2 and coverage >= 0.60:
                matched.append(phrase)

    return tuple(matched)


def _bm25_field_score(
    query_tokens: Sequence[str],
    field_tokens: Sequence[str],
    avgdl: float,
    norm_idf: dict[str, float],
) -> float:
    if not field_tokens or not query_tokens:
        return 0.0
    dl = len(field_tokens)
    denom_base = BM25_K1 * (1.0 - BM25_B + BM25_B * (dl / max(avgdl, 1.0)))
    score = 0.0
    for tok in query_tokens:
        tf = field_tokens.count(tok)
        if tf == 0:
            continue
        idf = norm_idf.get(tok, 0.0)
        score += idf * (tf * (BM25_K1 + 1.0)) / (tf + denom_base)
    return score


def check_route_postconditions(result: RouteResult, cfg: RouterConfig) -> None:
    """Raise ValueError if *result* violates the routing contract (IP-1)."""
    if result.decision not in (HIGH_CONFIDENCE, AMBIGUOUS, NO_MATCH):
        raise ValueError(f"route postcondition: unknown decision {result.decision!r}")
    if not (math.isfinite(result.margin) and result.margin >= 0.0):
        raise ValueError(f"route postcondition: invalid margin {result.margin!r}")
    for cand in result.candidates:
        if not (math.isfinite(cand.score) and 0.0 <= cand.score <= 1.0):
            raise ValueError(
                f"route postcondition: score out of [0, 1] for {cand.name!r}"
            )
    if len(set(result.selected)) != len(result.selected):
        raise ValueError("route postcondition: duplicate names in selected")
    if len(result.selected) > cfg.top_k:
        raise ValueError("route postcondition: selected exceeds top_k")
    if result.decision == NO_MATCH and result.selected:
        raise ValueError("route postcondition: NO_MATCH must not select skills")
    if result.decision == HIGH_CONFIDENCE:
        if len(result.selected) != 1:
            raise ValueError("route postcondition: HIGH_CONFIDENCE needs one skill")
        top = next((c for c in result.candidates if c.name == result.selected[0]), None)
        if top is None:
            raise ValueError("route postcondition: HIGH_CONFIDENCE not in candidates")
        if top.vetoed:
            raise ValueError(
                f"route postcondition: HIGH_CONFIDENCE on vetoed skill {top.name!r}"
            )
        if top.score < cfg.high_threshold or result.margin < cfg.min_margin:
            raise ValueError(
                "route postcondition: HIGH_CONFIDENCE below threshold or margin"
            )


def route_skills(
    prompt: str,
    catalog: Sequence[SkillRecord],
    *,
    files: Sequence[str] = (),
    cwd: Path | None = None,
    config: RouterConfig | None = None,
) -> RouteResult:
    """Score *catalog* against *prompt* + context and return a 3-band RouteResult."""
    t0 = time.perf_counter()
    cfg = config or RouterConfig()
    fingerprint = compute_catalog_fingerprint(catalog)

    if not catalog:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return RouteResult(
            decision=NO_MATCH,
            selected=(),
            candidates=(),
            margin=0.0,
            elapsed_ms=elapsed_ms,
            skills_scanned=0,
            decision_reason="no_match_empty_catalog",
            catalog_fingerprint=fingerprint,
        )

    query_tokens_list = tokenize(prompt)
    unique_query_tokens = list(dict.fromkeys(query_tokens_list))
    if not unique_query_tokens:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        reason = (
            "no_match_empty_prompt"
            if not prompt or not prompt.strip()
            else "no_match_no_query_tokens"
        )
        return RouteResult(
            decision=NO_MATCH,
            selected=(),
            candidates=(),
            margin=0.0,
            elapsed_ms=elapsed_ms,
            skills_scanned=len(catalog),
            decision_reason=reason,
            catalog_fingerprint=fingerprint,
        )
    query_token_set = set(unique_query_tokens)

    # Precompute document frequencies and normalized IDF across catalog
    n_docs = len(catalog)
    df: dict[str, int] = {}
    for skill in catalog:
        doc_terms = (
            set(skill.name_tokens) | set(skill.tag_tokens) | set(skill.desc_tokens)
        )
        for term in doc_terms:
            df[term] = df.get(term, 0) + 1

    max_idf = math.log((n_docs + 1.0) / 1.5) + 0.5
    norm_idf: dict[str, float] = {}
    for tok in unique_query_tokens:
        freq = df.get(tok, 0)
        if freq > 0:
            idf = math.log((n_docs + 1.0) / (freq + 0.5)) + 0.5
            norm_idf[tok] = idf / max_idf

    avg_name = sum(len(s.name_tokens) for s in catalog) / n_docs
    avg_tags = sum(len(s.tag_tokens) for s in catalog) / n_docs
    avg_desc = sum(len(s.desc_tokens) for s in catalog) / n_docs

    # Prepare context signals (normalized symmetrically with skill tokens)
    explicit_files = [f.strip() for f in files if f.strip()]
    cwd_paths = _shallow_scan_cwd(cwd) if cwd is not None else []
    explicit_ctx_tags = {
        tok
        for tag in infer_context_tags(explicit_files)
        for tok in tokenize(tag, remove_stopwords=False)
    }
    cwd_ctx_tags = {
        tok
        for tag in infer_context_tags(cwd_paths)
        for tok in tokenize(tag, remove_stopwords=False)
    }
    all_ctx_paths = explicit_files + cwd_paths

    scored: list[CandidateScore] = []
    for skill in catalog:
        name_bm25 = _bm25_field_score(
            unique_query_tokens, skill.name_tokens, avg_name, norm_idf
        )
        tags_bm25 = _bm25_field_score(
            unique_query_tokens, skill.tag_tokens, avg_tags, norm_idf
        )
        desc_bm25 = _bm25_field_score(
            unique_query_tokens, skill.desc_tokens, avg_desc, norm_idf
        )

        raw_lex = (
            WEIGHT_NAME * name_bm25
            + WEIGHT_TAGS * tags_bm25
            + WEIGHT_DESCRIPTION * desc_bm25
        )
        lex_conf = raw_lex / (raw_lex + SCORE_CALIBRATION_K) if raw_lex > 0.0 else 0.0

        skill_doc_terms = (
            set(skill.name_tokens) | set(skill.tag_tokens) | set(skill.desc_tokens)
        )
        matched_tokens = tuple(
            tok for tok in unique_query_tokens if tok in skill_doc_terms
        )

        # Context boost only applies when there is lexical relevance
        ctx_boost = 0.0
        if lex_conf > 0.0:
            skill_ctx_terms = set(skill.name_tokens) | set(skill.tag_tokens)
            if _matches_file_globs(skill.file_globs, all_ctx_paths):
                ctx_boost += 0.22
            if explicit_ctx_tags and (skill_ctx_terms & explicit_ctx_tags):
                ctx_boost += 0.18
            elif cwd_ctx_tags and (skill_ctx_terms & cwd_ctx_tags):
                ctx_boost += 0.08
            ctx_boost = min(ctx_boost, 0.28)

        combined = min(1.0, lex_conf + ctx_boost)

        # Hard DO NOT trigger veto
        veto_reasons = check_vetoes(skill, prompt, query_token_set)
        vetoed = bool(veto_reasons)
        if vetoed:
            combined = combined * VETO_PENALTY_FACTOR

        scored.append(
            CandidateScore(
                name=skill.name,
                score=combined,
                lexical_score=lex_conf,
                context_boost=ctx_boost,
                vetoed=vetoed,
                veto_reasons=veto_reasons,
                matched_tokens=matched_tokens,
                path=skill.path,
            )
        )

    # Deterministic sort: score desc, non-vetoed before vetoed, name asc
    scored.sort(key=lambda c: (-c.score, c.vetoed, c.name))

    top1 = scored[0]
    top2_score = scored[1].score if len(scored) > 1 else 0.0
    margin = max(0.0, top1.score - top2_score)

    if (
        top1.score >= cfg.high_threshold
        and margin >= cfg.min_margin
        and not top1.vetoed
    ):
        decision = HIGH_CONFIDENCE
        decision_reason = "high_confidence_clear_margin"
        selected = (top1.name,)
    elif top1.score >= cfg.low_threshold:
        decision = AMBIGUOUS
        if top1.vetoed:
            decision_reason = "ambiguous_top_vetoed"
        elif top1.score >= cfg.high_threshold:
            decision_reason = "ambiguous_narrow_margin"
        else:
            decision_reason = "ambiguous_mid_score"
        shortlist = [
            c.name for c in scored if c.score >= cfg.low_threshold and not c.vetoed
        ]
        if not shortlist:
            shortlist = [c.name for c in scored[: cfg.top_k] if c.score > 0.0]
        selected = tuple(shortlist[: cfg.top_k])
    else:
        decision = NO_MATCH
        selected = ()
        lex_matched = [c for c in scored if c.lexical_score > 0.0]
        if lex_matched and all(c.vetoed for c in lex_matched):
            decision_reason = "no_match_all_vetoed"
        else:
            decision_reason = "no_match_below_low_threshold"

    top_candidates = tuple(c for c in scored[: cfg.top_k] if c.score > 0.0 or c.vetoed)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    result = RouteResult(
        decision=decision,
        selected=selected,
        candidates=top_candidates,
        margin=margin,
        elapsed_ms=elapsed_ms,
        skills_scanned=len(catalog),
        decision_reason=decision_reason,
        catalog_fingerprint=fingerprint,
    )
    check_route_postconditions(result, cfg)
    return result


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.skill_router",
        description="Deterministic local skill router (Jev 3-band decision policy).",
    )
    parser.add_argument(
        "--prompt",
        required=True,
        help="User prompt or task description to route.",
    )
    parser.add_argument(
        "--vault",
        default=None,
        help="Vault root path (defaults to VAULT_ROOT, workspace descriptor, or repo vault/).",
    )
    parser.add_argument(
        "--cwd",
        default=None,
        help="Optional working directory for shallow context scan.",
    )
    parser.add_argument(
        "--files",
        default=None,
        help="Optional comma-separated list of touched file paths.",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=DEFAULT_TOP_K,
        help=f"Maximum candidate shortlist size (default: {DEFAULT_TOP_K}).",
    )
    parser.add_argument(
        "--high-threshold",
        type=float,
        default=DEFAULT_HIGH_THRESHOLD,
        help=f"Minimum score for HIGH_CONFIDENCE (default: {DEFAULT_HIGH_THRESHOLD}).",
    )
    parser.add_argument(
        "--low-threshold",
        type=float,
        default=DEFAULT_LOW_THRESHOLD,
        help=f"Minimum score for AMBIGUOUS (default: {DEFAULT_LOW_THRESHOLD}).",
    )
    parser.add_argument(
        "--min-margin",
        type=float,
        default=DEFAULT_MIN_MARGIN,
        help=f"Minimum top1-top2 margin for HIGH_CONFIDENCE (default: {DEFAULT_MIN_MARGIN}).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="emit_json",
        help="Emit routing result as clean JSON.",
    )
    return parser


def dormant_harvest_notices(
    prompt: str,
    vault_path: Path,
    *,
    files: Sequence[str] = (),
    cwd: Path | None = None,
) -> list[str]:
    """Return non-blocking notices for dormant harvest IPs matching detected domains.

    Reuses existing prompt tokens and file/cwd context tags intersected with
    ``harvest_ip_ledger.TRIGGER_DOMAINS``; never raises or blocks routing.
    """
    try:
        from src._vault import resolve_note
        from src.harvest_ip_ledger import TRIGGER_DOMAINS, dormant_ips, load_ledger
    except ImportError:  # pragma: no cover - direct-invocation fallback
        from _vault import resolve_note  # type: ignore[no-redef]
        from harvest_ip_ledger import (  # type: ignore[no-redef]
            TRIGGER_DOMAINS,
            dormant_ips,
            load_ledger,
        )

    explicit_files = [f.strip() for f in files if f.strip()]
    raw_prompt_tokens = {
        _singularize(tok)
        for tok in _TOKEN_RE.findall(normalize_text(prompt))
        if len(tok) >= 2 and tok not in STOPWORDS
    }
    detected = (
        infer_context_tags(explicit_files) | raw_prompt_tokens | set(tokenize(prompt))
    )
    base_domains = [domain for domain in TRIGGER_DOMAINS if domain in detected]
    if not base_domains and cwd is None:
        return []

    try:
        ledger_path = resolve_note(
            vault_path, "10_Specs/arquitectura/harvest-ip-ledger.json"
        )
    except (ValueError, OSError):
        return []
    if not ledger_path.is_file():
        return []
    try:
        ips = load_ledger(ledger_path)
    except (ValueError, OSError, json.JSONDecodeError):
        return []

    triggered_domains = {
        domain for item in ips if item.trigger_when for domain in item.trigger_when
    }
    if not triggered_domains:
        return []

    if cwd is not None and (triggered_domains - detected):
        detected |= infer_context_tags(_shallow_scan_cwd(cwd))

    domains = [domain for domain in TRIGGER_DOMAINS if domain in detected]
    if not domains:
        return []

    notices: list[str] = []
    for domain in domains:
        matches = dormant_ips(ips, domain)
        if matches:
            summary = "; ".join(f"{item.id} ({item.title})" for item in matches)
            notices.append(f"Harvest IPs dormidos para {domain}: {summary}")
    return notices


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    vault_path = resolve_default_vault(args.vault)
    catalog = load_skill_catalog(vault_path)
    files = (
        [f.strip() for f in args.files.split(",") if f.strip()] if args.files else []
    )
    cwd = Path(args.cwd).expanduser() if args.cwd else None

    try:
        config = RouterConfig(
            high_threshold=args.high_threshold,
            low_threshold=args.low_threshold,
            min_margin=args.min_margin,
            top_k=args.top_k,
        )
    except ValueError as exc:
        parser.error(str(exc))

    result = route_skills(
        args.prompt,
        catalog,
        files=files,
        cwd=cwd,
        config=config,
    )

    if args.emit_json:
        print(json.dumps(result.to_dict(), ensure_ascii=False))
    else:
        print(f"Decision: {result.decision} ({result.decision_reason})")
        print(
            f"Selected: {', '.join(result.selected) if result.selected else '(none)'}"
        )
        print(
            f"Margin: {result.margin:.4f} | Scanned: {result.skills_scanned} "
            f"| Fingerprint: {result.catalog_fingerprint} | {result.elapsed_ms:.2f} ms"
        )
        for cand in result.candidates:
            veto_tag = " [VETOED]" if cand.vetoed else ""
            print(
                f"  - {cand.name}: {cand.score:.4f} "
                f"(lex={cand.lexical_score:.4f}, ctx={cand.context_boost:.4f}){veto_tag}"
            )
        for notice in dormant_harvest_notices(
            args.prompt, vault_path, files=files, cwd=cwd
        ):
            print(notice)
    return 0


if __name__ == "__main__":
    sys.exit(main())
