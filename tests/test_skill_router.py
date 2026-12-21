"""Behavioral evaluation and unit tests for src/skill_router.py."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
import json
import math
from pathlib import Path
import re

import pytest

from src import skill_router
from src.skill_router import (
    AMBIGUOUS,
    HIGH_CONFIDENCE,
    NO_MATCH,
    RouterConfig,
    CandidateScore,
    RouteResult,
    check_route_postconditions,
    compute_catalog_fingerprint,
    dormant_harvest_notices,
    load_skill_catalog,
    main,
    parse_frontmatter,
    route_skills,
    tokenize,
)

REAL_VAULT = Path(__file__).resolve().parent.parent / "vault"


def _write_skill(vault_dir: Path, slug: str, content: str) -> Path:
    skill_dir = vault_dir / "30_Skills" / "skills" / slug
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(content, encoding="utf-8")
    return skill_md


@pytest.fixture()
def synthetic_vault(tmp_path: Path) -> Path:
    """Create a small deterministic synthetic skill catalog."""
    _write_skill(
        tmp_path,
        "ui-components",
        """---
name: ui-components
description: Build and style responsive React UI components, layouts, and accessible design tokens.
tags: [skill, ui, frontend, react, css]
file_globs: ["*.tsx", "*.css"]
---
# UI Components

Use when creating or refactoring frontend UI components.
""",
    )
    _write_skill(
        tmp_path,
        "ci-pipeline-builder",
        """---
name: ci-pipeline-builder
description: Design and update GitHub Actions CI workflows, pipelines, and release automation.
tags: [skill, ci, github, workflow, pipeline]
do_not_trigger:
  - "local lint checks"
---
# CI Pipeline Builder

DO NOT trigger for quick local unit tests or formatting checks.
""",
    )
    _write_skill(
        tmp_path,
        "pytest-regression",
        """---
name: pytest-regression
description: Write regression tests in pytest to lock down bug fixes and verify backend logic.
tags: [skill, testing, pytest, regression]
---
# Pytest Regression

Use after fixing bugs in Python backend modules.
""",
    )
    _write_skill(
        tmp_path,
        "vault-audit",
        """---
name: vault-audit
description: Audit Obsidian vault frontmatter metadata and find broken wikilinks before closing tasks.
tags: [skill, vault, metadata, audit]
---
# Vault Audit

Read-only verification of vault health.
""",
    )
    return tmp_path


def test_ui_prompt_with_tsx_context_routes_high_confidence(
    synthetic_vault: Path,
) -> None:
    catalog = load_skill_catalog(synthetic_vault)
    result = route_skills(
        "update button layout styling in react component",
        catalog,
        files=["src/components/Button.tsx", "src/styles/theme.css"],
    )

    assert result.decision == HIGH_CONFIDENCE
    assert result.selected == ("ui-components",)
    assert result.candidates[0].name == "ui-components"
    assert result.candidates[0].context_boost > 0.0
    assert result.candidates[0].vetoed is False
    assert result.margin >= 0.15


def test_do_not_trigger_veto_prevents_misfire_from_frontmatter_and_body(
    synthetic_vault: Path,
) -> None:
    catalog = load_skill_catalog(synthetic_vault)

    # Frontmatter veto phrase: "local lint checks"
    res_fm = route_skills(
        "run local lint checks for ci workflow",
        catalog,
        config=RouterConfig(top_k=4),
    )
    ci_cand_fm = next(c for c in res_fm.candidates if c.name == "ci-pipeline-builder")
    assert ci_cand_fm.vetoed is True
    assert ci_cand_fm.veto_reasons
    assert not (
        res_fm.decision == HIGH_CONFIDENCE and "ci-pipeline-builder" in res_fm.selected
    )

    # Body veto phrase: "quick local unit tests"
    res_body = route_skills(
        "run quick local unit tests on ci pipeline",
        catalog,
        config=RouterConfig(top_k=4),
    )
    ci_cand_body = next(
        c for c in res_body.candidates if c.name == "ci-pipeline-builder"
    )
    assert ci_cand_body.vetoed is True
    assert not (
        res_body.decision == HIGH_CONFIDENCE
        and "ci-pipeline-builder" in res_body.selected
    )


def test_ambiguous_prompt_returns_shortlist_within_top_k(tmp_path: Path) -> None:
    _write_skill(
        tmp_path,
        "deploy-aws",
        """---
name: deploy-aws
description: Deploy backend service containers and release artifacts to cloud infrastructure.
tags: [skill, deploy, cloud, release]
---
""",
    )
    _write_skill(
        tmp_path,
        "deploy-gcp",
        """---
name: deploy-gcp
description: Deploy backend service containers and release artifacts to cloud infrastructure.
tags: [skill, deploy, cloud, release]
---
""",
    )
    _write_skill(
        tmp_path,
        "deploy-azure",
        """---
name: deploy-azure
description: Deploy backend service containers and release artifacts to cloud infrastructure.
tags: [skill, deploy, cloud, release]
---
""",
    )

    catalog = load_skill_catalog(tmp_path)
    result = route_skills(
        "deploy backend service containers to cloud",
        catalog,
        config=RouterConfig(top_k=2),
    )

    assert result.decision == AMBIGUOUS
    assert 1 <= len(result.selected) <= 2
    assert len(result.candidates) <= 2
    assert result.margin < 0.15


def test_unrelated_chitchat_returns_no_match_even_with_cwd(
    synthetic_vault: Path, tmp_path: Path
) -> None:
    # Create a workspace with tests/ so --cwd has context signals
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests" / "test_sample.py").write_text("", encoding="utf-8")

    catalog = load_skill_catalog(synthetic_vault)
    result = route_skills("hola como estas", catalog, cwd=tmp_path)

    assert result.decision == NO_MATCH
    assert result.selected == ()
    assert result.candidates == ()
    assert result.margin == 0.0


def test_frontmatter_parser_handles_multiline_and_lists() -> None:
    raw = """---
name: sample-skill
description: >
  First line of description
  second line of description.
tags: [skill, alpha, "beta-tag"]
do_not_trigger:
  - "database migration"
  - "production deploy"
file_globs: ["*.py"]
---
# Sample

Do not use for manual hotfixes.
"""
    fm, body = parse_frontmatter(raw)
    assert fm["name"] == "sample-skill"
    assert "First line of description second line" in fm["description"]
    assert fm["tags"] == ["skill", "alpha", "beta-tag"]
    assert fm["do_not_trigger"] == ["database migration", "production deploy"]
    assert fm["file_globs"] == ["*.py"]
    assert "manual hotfixes" in body


def test_cli_json_output_contract(
    synthetic_vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = main(
        [
            "--vault",
            str(synthetic_vault),
            "--prompt",
            "audit vault frontmatter metadata and broken wikilinks",
            "--top-k",
            "3",
            "--json",
        ]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)

    expected_keys = {
        "decision",
        "decision_reason",
        "selected",
        "candidates",
        "margin",
        "elapsed_ms",
        "skills_scanned",
        "catalog_fingerprint",
    }
    assert set(payload.keys()) == expected_keys
    assert payload["decision"] == HIGH_CONFIDENCE
    assert payload["decision_reason"] == "high_confidence_clear_margin"
    assert payload["selected"] == ["vault-audit"]
    assert payload["skills_scanned"] == 4
    assert isinstance(payload["elapsed_ms"], float)
    assert re.fullmatch(r"[0-9a-f]{12}", payload["catalog_fingerprint"])


@pytest.mark.skipif(
    not (REAL_VAULT / "30_Skills" / "skills").is_dir(),
    reason="Real vault not present",
)
def test_real_vault_smoke_routing() -> None:
    catalog = load_skill_catalog(REAL_VAULT)
    assert len(catalog) >= 10

    vault_res = route_skills("revisar links rotos y metadata del vault", catalog)
    assert vault_res.decision == HIGH_CONFIDENCE
    assert vault_res.selected == ("vault-metadata-audit",)

    test_res = route_skills(
        "write regression tests after backend bug fix",
        catalog,
        files=["tests/test_api.py"],
    )
    assert test_res.decision == HIGH_CONFIDENCE
    assert test_res.selected == ("ai-regression-testing",)

    chat_res = route_skills("hola como estas", catalog)
    assert chat_res.decision == NO_MATCH
    assert chat_res.selected == ()


_REAL_VAULT_SKIP = pytest.mark.skipif(
    not (REAL_VAULT / "30_Skills" / "skills").is_dir(),
    reason="Real vault not present",
)


@_REAL_VAULT_SKIP
@pytest.mark.parametrize(
    ("prompt", "expected_decision", "expected_selected"),
    [
        (
            "audit vault frontmatter metadata and broken wikilinks",
            HIGH_CONFIDENCE,
            ("vault-metadata-audit",),
        ),
        (
            "run playwright browser e2e verification and capture screenshot",
            HIGH_CONFIDENCE,
            ("playwright-cli-workflow",),
        ),
        (
            "production outage error 500 incident triage investigation",
            HIGH_CONFIDENCE,
            ("incident-triage",),
        ),
        (
            "manage orca worktree and terminal session control",
            HIGH_CONFIDENCE,
            ("orca-workflow",),
        ),
        (
            "hola, buenos dias",
            NO_MATCH,
            (),
        ),
    ],
    ids=[
        "vault-metadata-audit",
        "playwright-cli-workflow",
        "incident-triage",
        "orca-workflow",
        "casual-chat-no-match",
    ],
)
def test_real_vault_multi_scenario_routing(
    prompt: str,
    expected_decision: str,
    expected_selected: tuple[str, ...],
) -> None:
    catalog = load_skill_catalog(REAL_VAULT)
    result = route_skills(prompt, catalog)

    assert result.decision == expected_decision
    assert result.selected == expected_selected
    if expected_decision == NO_MATCH:
        assert list(result.selected) == []


@_REAL_VAULT_SKIP
@pytest.mark.parametrize(
    ("prompt", "expected_slug"),
    [
        (
            "investiga en paralelo tres opciones de librerías de colas y compáralas sin tocar el código",
            "parallel-readonly-scouts",
        ),
        (
            "necesito que un especialista en arquitectura de seguridad revise el diseño de autenticación",
            "codex-e2-specialists",
        ),
        (
            "lanza varias investigaciones independientes en paralelo sobre opciones de caché y consolida los hallazgos sin modificar nada",
            "parallel-readonly-scouts",
        ),
        (
            "run independent read-only investigations in parallel and merge the findings",
            "parallel-readonly-scouts",
        ),
        (
            "quiero que un especialista SRE de fiabilidad revise nuestras alertas",
            "codex-e2-specialists",
        ),
        (
            "necesito un especialista en pruebas de API para este endpoint",
            "codex-e2-specialists",
        ),
        (
            "select a specialist agent for software architecture",
            "codex-e2-specialists",
        ),
    ],
    ids=[
        "parallel-readonly-scouts",
        "codex-e2-specialists",
        "parallel-readonly-scouts-cache-holdout",
        "parallel-readonly-scouts-english-holdout",
        "codex-e2-specialists-sre-holdout",
        "codex-e2-specialists-api-holdout",
        "codex-e2-specialists-architecture-holdout",
    ],
)
def test_real_vault_unnamed_tool_prompts_route_high_confidence(
    prompt: str,
    expected_slug: str,
) -> None:
    catalog = load_skill_catalog(REAL_VAULT)
    result = route_skills(prompt, catalog)

    assert result.decision == HIGH_CONFIDENCE
    assert result.selected == (expected_slug,)


@_REAL_VAULT_SKIP
def test_real_vault_do_not_trigger_veto_prevents_misfire() -> None:
    catalog = load_skill_catalog(REAL_VAULT)
    full_cfg = RouterConfig(top_k=len(catalog))

    # Veto on vault-metadata-audit ("write new vault note") prevents misfire
    # when the user is writing a note rather than auditing links/schema.
    note_res = route_skills(
        "write a new vault note with frontmatter metadata",
        catalog,
        config=full_cfg,
    )
    audit_cand = next(
        c for c in note_res.candidates if c.name == "vault-metadata-audit"
    )
    assert audit_cand.vetoed is True
    assert audit_cand.veto_reasons
    assert "vault-metadata-audit" not in note_res.selected
    assert "using-vault-bridges" in note_res.selected

    # Veto on fbk-orchestration ("orca worktree terminal") prevents misfire
    # when the user wants direct Orca worktree/terminal control.
    orca_res = route_skills(
        "open an orca worktree and terminal session for orchestration",
        catalog,
        config=full_cfg,
    )
    orch_cand = next(c for c in orca_res.candidates if c.name == "fbk-orchestration")
    assert orch_cand.vetoed is True
    assert orch_cand.veto_reasons
    assert "fbk-orchestration" not in orca_res.selected
    assert orca_res.decision == HIGH_CONFIDENCE
    assert orca_res.selected == ("orca-workflow",)


@_REAL_VAULT_SKIP
def test_real_vault_calibrated_skills_expose_do_not_trigger() -> None:
    catalog = {skill.name: skill for skill in load_skill_catalog(REAL_VAULT)}
    calibrated = (
        "vault-metadata-audit",
        "using-vault-bridges",
        "continuous-learning-loop",
        "fbk-orchestration",
        "ci-verification",
        "playwright-cli-workflow",
        "council",
        "orca-workflow",
        "incident-triage",
        "api-building",
    )
    for skill_name in calibrated:
        assert skill_name in catalog
        assert len(catalog[skill_name].do_not_trigger) >= 2


# ---------------------------------------------------------------------------
# Hardening tests: RouterConfig, edge cases, catalog_fingerprint, holdout suite
# ---------------------------------------------------------------------------


def test_router_config_is_frozen_and_validates_invariants() -> None:
    # Valid boundary configuration
    edge_cfg = RouterConfig(
        low_threshold=0.0,
        high_threshold=1.0,
        min_margin=0.0,
        top_k=1,
    )
    assert edge_cfg.low_threshold == 0.0
    assert edge_cfg.high_threshold == 1.0
    assert edge_cfg.min_margin == 0.0
    assert edge_cfg.top_k == 1

    with pytest.raises(FrozenInstanceError):
        edge_cfg.high_threshold = 0.8  # type: ignore[misc]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"low_threshold": -0.01, "high_threshold": 0.65},
        {"low_threshold": 0.30, "high_threshold": 1.01},
        {"low_threshold": 0.65, "high_threshold": 0.65},
        {"low_threshold": 0.80, "high_threshold": 0.40},
        {"low_threshold": math.nan, "high_threshold": 0.65},
        {"low_threshold": 0.30, "high_threshold": math.inf},
        {"min_margin": -0.05},
        {"min_margin": math.nan},
        {"min_margin": math.inf},
        {"top_k": 0},
        {"top_k": -3},
        {"top_k": True},
    ],
    ids=[
        "negative-low",
        "high-above-one",
        "equal-thresholds",
        "low-above-high",
        "nan-low",
        "inf-high",
        "negative-margin",
        "nan-margin",
        "inf-margin",
        "zero-top-k",
        "negative-top-k",
        "bool-top-k",
    ],
)
def test_router_config_rejects_invalid_values(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        RouterConfig(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("prompt", "expected_reason"),
    [
        ("", "no_match_empty_prompt"),
        ("   \t\n  ", "no_match_empty_prompt"),
        ("el la de", "no_match_no_query_tokens"),
        ("the and or of", "no_match_no_query_tokens"),
    ],
    ids=["empty", "whitespace", "spanish-stopwords", "english-stopwords"],
)
def test_empty_whitespace_and_stopwords_prompt_never_raises(
    synthetic_vault: Path,
    prompt: str,
    expected_reason: str,
) -> None:
    catalog = load_skill_catalog(synthetic_vault)
    result = route_skills(prompt, catalog)

    assert result.decision == NO_MATCH
    assert result.decision_reason == expected_reason
    assert result.selected == ()
    assert result.candidates == ()
    assert result.margin == 0.0
    assert result.skills_scanned == len(catalog)
    assert re.fullmatch(r"[0-9a-f]{12}", result.catalog_fingerprint)


def test_empty_catalog_returns_no_match_with_fingerprint() -> None:
    result = route_skills("audit vault metadata", [])

    assert result.decision == NO_MATCH
    assert result.decision_reason == "no_match_empty_catalog"
    assert result.selected == ()
    assert result.candidates == ()
    assert result.skills_scanned == 0
    assert re.fullmatch(r"[0-9a-f]{12}", result.catalog_fingerprint)


def test_exact_tie_between_two_skills_is_ambiguous(tmp_path: Path) -> None:
    shared_body = """---
name: {name}
description: Deploy container workloads and manage Kubernetes release rollouts in production clusters.
tags: [skill, kubernetes, deploy, rollout]
---
"""
    _write_skill(tmp_path, "cluster-alpha", shared_body.format(name="cluster-alpha"))
    _write_skill(tmp_path, "cluster-beta", shared_body.format(name="cluster-beta"))

    catalog = load_skill_catalog(tmp_path)
    result = route_skills(
        "cluster deploy container workloads kubernetes release rollout", catalog
    )

    assert result.decision == AMBIGUOUS
    assert result.decision_reason == "ambiguous_narrow_margin"
    assert result.margin == 0.0
    assert set(result.selected) == {"cluster-alpha", "cluster-beta"}


def test_accent_and_case_insensitive_do_not_trigger_veto(tmp_path: Path) -> None:
    _write_skill(
        tmp_path,
        "db-ops",
        """---
name: db-ops
description: Inspect database schemas, query plans, and PostgreSQL index statistics.
tags: [skill, database, postgres, schema]
do_not_trigger:
  - "Migración Producción"
  - "borrado masivo"
---
""",
    )

    catalog = load_skill_catalog(tmp_path)

    # Unaccented uppercase prompt matches accented mixed-case veto
    res_unaccented = route_skills(
        "MIGRACION PRODUCCION de database postgres schema", catalog
    )
    assert res_unaccented.decision == NO_MATCH
    assert res_unaccented.decision_reason == "no_match_all_vetoed"
    assert res_unaccented.selected == ()
    assert res_unaccented.candidates[0].vetoed is True

    # Accented uppercase prompt matches unaccented lowercase veto
    res_accented = route_skills("BORRADO MASÍVO en database postgres schema", catalog)
    assert res_accented.decision == NO_MATCH
    assert res_accented.decision_reason == "no_match_all_vetoed"
    assert res_accented.selected == ()
    assert res_accented.candidates[0].vetoed is True


def test_catalog_fingerprint_stable_and_sensitive_to_one_byte_edit(
    synthetic_vault: Path,
) -> None:
    catalog_a = load_skill_catalog(synthetic_vault)
    catalog_b = load_skill_catalog(synthetic_vault)

    fp_a = compute_catalog_fingerprint(catalog_a)
    fp_b = compute_catalog_fingerprint(catalog_b)
    res_a = route_skills("audit vault metadata", catalog_a)
    res_b = route_skills("audit vault metadata", catalog_b)

    assert re.fullmatch(r"[0-9a-f]{12}", fp_a)
    assert fp_a == fp_b == res_a.catalog_fingerprint == res_b.catalog_fingerprint

    # Flip 1 byte in a single SKILL.md
    target_skill = synthetic_vault / "30_Skills" / "skills" / "vault-audit" / "SKILL.md"
    original = target_skill.read_bytes()
    target_skill.write_bytes(original + b" ")

    catalog_edited = load_skill_catalog(synthetic_vault)
    fp_edited = compute_catalog_fingerprint(catalog_edited)
    res_edited = route_skills("audit vault metadata", catalog_edited)

    assert re.fullmatch(r"[0-9a-f]{12}", fp_edited)
    assert fp_edited == res_edited.catalog_fingerprint
    assert fp_edited != fp_a


@pytest.fixture()
def frozen_holdout_vault(tmp_path: Path) -> Path:
    """Deterministic multi-domain catalog for the frozen holdout regression suite."""
    _write_skill(
        tmp_path,
        "ui-components",
        """---
name: ui-components
description: Build and style responsive React UI components, layouts, and accessible design tokens.
tags: [skill, ui, frontend, react, css]
file_globs: ["*.tsx", "*.css"]
---
""",
    )
    _write_skill(
        tmp_path,
        "vault-metadata-audit",
        """---
name: vault-metadata-audit
description: Audit Obsidian vault frontmatter metadata, tags, and broken wikilinks before closing tasks.
tags: [skill, vault, metadata, audit]
do_not_trigger:
  - "escribir nueva nota"
---
""",
    )
    _write_skill(
        tmp_path,
        "ci-cd-workflows",
        """---
name: ci-cd-workflows
description: Design and maintain GitHub Actions CI workflows, build matrices, and release pipelines.
tags: [skill, ci, github, workflow, pipeline]
do_not_trigger:
  - "running checks after a local edit"
---
""",
    )
    _write_skill(
        tmp_path,
        "incident-triage",
        """---
name: incident-triage
description: Triage production outages, HTTP 500 spikes, and live service incident investigations.
tags: [skill, observability, incident, outage, troubleshooting]
---
""",
    )
    _write_skill(
        tmp_path,
        "fbk-orchestration",
        """---
name: fbk-orchestration
description: Coordinate supervised multi-agent orchestration waves, task dispatch, and worker DAG execution.
tags: [skill, orchestration, dispatch, supervisor]
do_not_trigger:
  - "orca worktree terminal"
---
""",
    )
    _write_skill(
        tmp_path,
        "orca-workflow",
        """---
name: orca-workflow
description: Manage Orca worktree lifecycle, terminal sessions, and workspace handoffs.
tags: [skill, orca, worktree, terminal]
---
""",
    )
    _write_skill(
        tmp_path,
        "playwright-cli-workflow",
        """---
name: playwright-cli-workflow
description: Run Playwright headless browser E2E verification, DOM assertions, and screenshot captures.
tags: [skill, browser, playwright, e2e, screenshot]
---
""",
    )
    _write_skill(
        tmp_path,
        "deploy-aws",
        """---
name: deploy-aws
description: Deploy backend service containers and release artifacts to cloud infrastructure.
tags: [skill, deploy, cloud, release]
---
""",
    )
    _write_skill(
        tmp_path,
        "deploy-gcp",
        """---
name: deploy-gcp
description: Deploy backend service containers and release artifacts to cloud infrastructure.
tags: [skill, deploy, cloud, release]
---
""",
    )
    return tmp_path


FROZEN_HOLDOUT_CASES = [
    pytest.param(
        "update responsive react button component styling and layout",
        ("src/components/Button.tsx",),
        HIGH_CONFIDENCE,
        "high_confidence_clear_margin",
        ("ui-components",),
        id="01-ui-high-confidence",
    ),
    pytest.param(
        "audit obsidian vault frontmatter metadata and broken wikilinks",
        (),
        HIGH_CONFIDENCE,
        "high_confidence_clear_margin",
        ("vault-metadata-audit",),
        id="02-vault-high-confidence",
    ),
    pytest.param(
        "update github actions ci workflow pipeline and build matrix",
        (".github/workflows/ci.yml",),
        HIGH_CONFIDENCE,
        "high_confidence_clear_margin",
        ("ci-cd-workflows",),
        id="03-ci-high-confidence",
    ),
    pytest.param(
        "production outage http 500 incident triage investigation",
        (),
        HIGH_CONFIDENCE,
        "high_confidence_clear_margin",
        ("incident-triage",),
        id="04-incident-high-confidence",
    ),
    pytest.param(
        "coordinate supervised multi-agent orchestration waves and worker dispatch",
        (),
        HIGH_CONFIDENCE,
        "high_confidence_clear_margin",
        ("fbk-orchestration",),
        id="05-orchestration-high-confidence",
    ),
    pytest.param(
        "run playwright browser e2e verification and capture screenshot",
        (),
        HIGH_CONFIDENCE,
        "high_confidence_clear_margin",
        ("playwright-cli-workflow",),
        id="06-playwright-high-confidence",
    ),
    pytest.param(
        "running checks after a local edit in ci github pipeline",
        (),
        NO_MATCH,
        "no_match_all_vetoed",
        (),
        id="07-veto-ci-all-vetoed",
    ),
    pytest.param(
        "ESCRIBÍR NUEVA NOTA con metadata del vault",
        (),
        NO_MATCH,
        "no_match_all_vetoed",
        (),
        id="08-veto-accent-case-insensitive",
    ),
    pytest.param(
        "open orca worktree terminal session for orchestration",
        (),
        HIGH_CONFIDENCE,
        "high_confidence_clear_margin",
        ("orca-workflow",),
        id="09-veto-orchestration-fallback-to-orca",
    ),
    pytest.param(
        "deploy backend service containers and release artifacts to cloud infrastructure",
        (),
        AMBIGUOUS,
        "ambiguous_narrow_margin",
        ("deploy-aws", "deploy-gcp"),
        id="10-exact-tie-ambiguous",
    ),
    pytest.param(
        "check screenshot",
        (),
        AMBIGUOUS,
        "ambiguous_mid_score",
        ("playwright-cli-workflow",),
        id="11-mid-score-ambiguous",
    ),
    pytest.param(
        "",
        (),
        NO_MATCH,
        "no_match_empty_prompt",
        (),
        id="12-empty-prompt",
    ),
    pytest.param(
        "   \t\n  ",
        (),
        NO_MATCH,
        "no_match_empty_prompt",
        (),
        id="13-whitespace-only-prompt",
    ),
    pytest.param(
        "el la de",
        (),
        NO_MATCH,
        "no_match_no_query_tokens",
        (),
        id="14-stopwords-only-prompt",
    ),
    pytest.param(
        "hola buenos dias gracias",
        (),
        NO_MATCH,
        "no_match_no_query_tokens",
        (),
        id="15-casual-greeting",
    ),
    pytest.param(
        "receta tradicional empanadas horno",
        (),
        NO_MATCH,
        "no_match_below_low_threshold",
        (),
        id="16-unrelated-query-no-match",
    ),
]


@pytest.mark.parametrize(
    (
        "prompt",
        "files",
        "expected_decision",
        "expected_reason",
        "expected_selected",
    ),
    FROZEN_HOLDOUT_CASES,
)
def test_frozen_holdout_regression_suite(
    frozen_holdout_vault: Path,
    prompt: str,
    files: tuple[str, ...],
    expected_decision: str,
    expected_reason: str,
    expected_selected: tuple[str, ...],
) -> None:
    catalog = load_skill_catalog(frozen_holdout_vault)
    result = route_skills(prompt, catalog, files=files)

    assert result.decision == expected_decision
    assert result.decision_reason == expected_reason
    assert result.selected == expected_selected
    assert re.fullmatch(r"[0-9a-f]{12}", result.catalog_fingerprint)
    if expected_reason == "ambiguous_narrow_margin":
        assert result.margin == 0.0


def test_internal_routing_latency_under_two_ms(frozen_holdout_vault: Path) -> None:
    catalog = load_skill_catalog(frozen_holdout_vault)
    # Warm up once, then measure median across 15 runs
    route_skills("audit vault frontmatter metadata", catalog)
    timings = sorted(
        route_skills(
            "audit vault frontmatter metadata and broken wikilinks", catalog
        ).elapsed_ms
        for _ in range(15)
    )
    median_ms = timings[len(timings) // 2]
    assert (
        median_ms < 2.0
    ), f"Expected median routing latency < 2.0 ms, got {median_ms:.3f} ms"


# ---------------------------------------------------------------------------
# Post-conditions of route_skills (harvest IP-1)
# ---------------------------------------------------------------------------


def _cand(name: str, score: float, vetoed: bool = False) -> CandidateScore:
    return CandidateScore(
        name=name,
        score=score,
        lexical_score=score,
        context_boost=0.0,
        vetoed=vetoed,
    )


def _result(
    decision: str,
    selected: tuple[str, ...],
    candidates: tuple[CandidateScore, ...],
    margin: float = 0.5,
) -> RouteResult:
    return RouteResult(
        decision=decision,
        selected=selected,
        candidates=candidates,
        margin=margin,
        elapsed_ms=0.0,
        skills_scanned=len(candidates),
    )


def test_postconditions_accept_valid_results() -> None:
    cfg = RouterConfig()
    check_route_postconditions(
        _result(HIGH_CONFIDENCE, ("a",), (_cand("a", 0.95), _cand("b", 0.1))), cfg
    )
    check_route_postconditions(
        _result(AMBIGUOUS, ("a", "b"), (_cand("a", 0.5), _cand("b", 0.45))), cfg
    )
    check_route_postconditions(_result(NO_MATCH, (), (), margin=0.0), cfg)


def test_postconditions_reject_high_confidence_on_vetoed_skill() -> None:
    bad = _result(HIGH_CONFIDENCE, ("a",), (_cand("a", 0.95, vetoed=True),))
    with pytest.raises(ValueError, match="vetoed"):
        check_route_postconditions(bad, RouterConfig())


@pytest.mark.parametrize(
    "bad",
    [
        _result("MAYBE", (), ()),
        _result(NO_MATCH, ("a",), (_cand("a", 0.1),)),
        _result(HIGH_CONFIDENCE, ("a", "b"), (_cand("a", 0.95), _cand("b", 0.9))),
        _result(HIGH_CONFIDENCE, ("z",), (_cand("a", 0.95),)),
        _result(HIGH_CONFIDENCE, ("a",), (_cand("a", 0.2),)),
        _result(HIGH_CONFIDENCE, ("a",), (_cand("a", 0.95),), margin=0.0),
        _result(AMBIGUOUS, ("a", "a"), (_cand("a", 0.5),)),
        _result(AMBIGUOUS, ("a",), (_cand("a", 1.5),)),
        _result(AMBIGUOUS, ("a",), (_cand("a", 0.5),), margin=-0.1),
    ],
)
def test_postconditions_reject_contract_violations(bad: RouteResult) -> None:
    with pytest.raises(ValueError, match="postcondition"):
        check_route_postconditions(bad, RouterConfig())


def test_postconditions_reject_selected_above_top_k() -> None:
    cfg = RouterConfig(top_k=1)
    bad = _result(AMBIGUOUS, ("a", "b"), (_cand("a", 0.5), _cand("b", 0.4)))
    with pytest.raises(ValueError, match="top_k"):
        check_route_postconditions(bad, cfg)


def _write_synthetic_ledger(vault_dir: Path, ips: list[dict]) -> Path:
    ledger_path = vault_dir / "10_Specs" / "arquitectura" / "harvest-ip-ledger.json"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(
        json.dumps({"schema_version": "1", "ips": ips}), encoding="utf-8"
    )
    return ledger_path


def test_cli_emits_dormant_harvest_notice_from_context_and_prompt(
    synthetic_vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_synthetic_ledger(
        synthetic_vault,
        [
            {
                "id": "test/IP-1",
                "harvest_note": "vault/10_Specs/arquitectura/n.md",
                "repo": "org/ui-kit",
                "title": "Audit determinista de UI",
                "status": "pending",
                "evidence": [],
                "notes": "",
                "trigger_when": ["frontend"],
            },
            {
                "id": "test/IP-2",
                "harvest_note": "vault/10_Specs/arquitectura/n.md",
                "repo": "org/auth-kit",
                "title": "Check de sesion",
                "status": "pending",
                "evidence": [],
                "notes": "",
                "trigger_when": ["auth"],
            },
        ],
    )

    code = main(
        [
            "--vault",
            str(synthetic_vault),
            "--prompt",
            "build responsive button component",
            "--files",
            "src/Button.tsx",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert (
        "Harvest IPs dormidos para frontend: test/IP-1 (Audit determinista de UI)"
        in out
    )
    assert "test/IP-2" not in out

    code = main(
        [
            "--vault",
            str(synthetic_vault),
            "--prompt",
            "revisar flujo auth",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "Harvest IPs dormidos para auth: test/IP-2 (Check de sesion)" in out
    assert "test/IP-1" not in out


def test_cli_dormant_notice_does_not_block_on_corrupt_ledger(
    synthetic_vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger_path = (
        synthetic_vault / "10_Specs" / "arquitectura" / "harvest-ip-ledger.json"
    )
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text("{not valid json", encoding="utf-8")

    code = main(
        [
            "--vault",
            str(synthetic_vault),
            "--prompt",
            "build frontend component",
            "--files",
            "src/App.tsx",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "Decision:" in out
    assert "Harvest IPs dormidos" not in out


def test_cli_json_mode_stays_clean_with_dormant_ips(
    synthetic_vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_synthetic_ledger(
        synthetic_vault,
        [
            {
                "id": "test/IP-1",
                "harvest_note": "vault/10_Specs/arquitectura/n.md",
                "repo": "org/ui-kit",
                "title": "Audit determinista de UI",
                "status": "pending",
                "evidence": [],
                "notes": "",
                "trigger_when": ["frontend"],
            }
        ],
    )
    code = main(
        [
            "--vault",
            str(synthetic_vault),
            "--prompt",
            "build frontend component",
            "--files",
            "src/App.tsx",
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert "decision" in payload


def test_cli_dormant_notice_missing_ledger_keeps_routing_working(
    synthetic_vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger_path = (
        synthetic_vault / "10_Specs" / "arquitectura" / "harvest-ip-ledger.json"
    )
    assert not ledger_path.exists()

    code = main(
        [
            "--vault",
            str(synthetic_vault),
            "--prompt",
            "build frontend component",
            "--files",
            "src/App.tsx",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "Decision:" in out
    assert "Harvest IPs dormidos" not in out


def test_cli_dormant_notice_skips_silently_on_vault_path_validation_error(
    synthetic_vault: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import src._vault as vault_mod

    def _reject_path(vault: Path, relative_path: str) -> Path:
        raise ValueError(f"Path escape detected: {relative_path}")

    monkeypatch.setattr(vault_mod, "resolve_note", _reject_path)

    code = main(
        [
            "--vault",
            str(synthetic_vault),
            "--prompt",
            "build frontend component",
            "--files",
            "src/App.tsx",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "Decision:" in out
    assert "Harvest IPs dormidos" not in out


def test_dormant_notices_skips_cwd_scan_when_no_ledger_or_no_triggers(
    synthetic_vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / "App.tsx").write_text(
        "export const App = () => null;", encoding="utf-8"
    )

    scan_calls: list[Path] = []
    real_scan = skill_router._shallow_scan_cwd

    def _spy_scan(cwd: Path) -> list[str]:
        scan_calls.append(cwd)
        return real_scan(cwd)

    monkeypatch.setattr(skill_router, "_shallow_scan_cwd", _spy_scan)

    # 1. Missing ledger: must not scan cwd.
    assert (
        dormant_harvest_notices("revisar proyecto", synthetic_vault, cwd=work_dir) == []
    )
    assert scan_calls == []

    # 2. Ledger exists but has no rows with trigger_when: must not scan cwd.
    _write_synthetic_ledger(
        synthetic_vault,
        [
            {
                "id": "test/IP-plain",
                "harvest_note": "vault/10_Specs/arquitectura/n.md",
                "repo": "org/ui-kit",
                "title": "Sin trigger",
                "status": "pending",
                "evidence": [],
                "notes": "",
            }
        ],
    )
    assert (
        dormant_harvest_notices("revisar proyecto", synthetic_vault, cwd=work_dir) == []
    )
    assert scan_calls == []

    # 3. Ledger has trigger_when, but prompt already matches all triggered domains: no scan.
    _write_synthetic_ledger(
        synthetic_vault,
        [
            {
                "id": "test/IP-1",
                "harvest_note": "vault/10_Specs/arquitectura/n.md",
                "repo": "org/ui-kit",
                "title": "Audit determinista de UI",
                "status": "pending",
                "evidence": [],
                "notes": "",
                "trigger_when": ["frontend"],
            }
        ],
    )
    notices = dormant_harvest_notices("revisar frontend", synthetic_vault, cwd=work_dir)
    assert notices == [
        "Harvest IPs dormidos para frontend: test/IP-1 (Audit determinista de UI)"
    ]
    assert scan_calls == []

    # 4. Prompt lacks the triggered domain, so cwd scan runs and finds frontend via App.tsx.
    notices = dormant_harvest_notices("revisar proyecto", synthetic_vault, cwd=work_dir)
    assert notices == [
        "Harvest IPs dormidos para frontend: test/IP-1 (Audit determinista de UI)"
    ]
    assert scan_calls == [work_dir]


ROUTING_RANK_CASES = [
    (
        "investiga en paralelo tres opciones de librerías de colas y compáralas sin tocar el código",
        "parallel-readonly-scouts",
    ),
    (
        "lanza varias investigaciones independientes en paralelo sobre opciones de caché y consolida los hallazgos sin modificar nada",
        "parallel-readonly-scouts",
    ),
    (
        "run independent read-only investigations in parallel and merge the findings",
        "parallel-readonly-scouts",
    ),
    (
        "explora en paralelo tres alternativas de base de datos sin escribir código",
        "parallel-readonly-scouts",
    ),
    (
        "busca en paralelo cómo resuelven otros proyectos el rate limiting, solo lectura",
        "parallel-readonly-scouts",
    ),
    (
        "necesito que un especialista en arquitectura de seguridad revise el diseño de autenticación",
        "codex-e2-specialists",
    ),
    (
        "quiero que un especialista SRE de fiabilidad revise nuestras alertas",
        "codex-e2-specialists",
    ),
    (
        "necesito un especialista en pruebas de API para este endpoint",
        "codex-e2-specialists",
    ),
    (
        "pick the right specialist agent for software architecture",
        "codex-e2-specialists",
    ),
    ("pide a un experto en DevOps que revise el pipeline", "codex-e2-specialists"),
    (
        "busca un especialista en redacción técnica para la documentación",
        "codex-e2-specialists",
    ),
]


@_REAL_VAULT_SKIP
@pytest.mark.parametrize(("prompt", "expected_slug"), ROUTING_RANK_CASES)
def test_real_vault_unnamed_tool_prompts_rank_first(
    prompt: str, expected_slug: str
) -> None:
    """Held-out phrasings (not copied into any description) must rank the
    right skill first even when confidence stays below HIGH_CONFIDENCE (D114)."""
    catalog = load_skill_catalog(REAL_VAULT)
    result = route_skills(prompt, catalog)
    assert result.candidates and result.candidates[0].name == expected_slug


@_REAL_VAULT_SKIP
@pytest.mark.parametrize(
    "prompt",
    [
        "¿Qué módulos llaman a build_child_env y cómo se conectan?",
        "show me the call graph of who calls spawn",
    ],
)
def test_real_vault_code_graph_route_high_confidence(prompt: str) -> None:
    """D015 route 1 (D112): who-calls-what questions route to code-graph."""
    result = route_skills(prompt, load_skill_catalog(REAL_VAULT))
    assert result.decision == HIGH_CONFIDENCE
    assert result.selected == ("code-graph",)


@_REAL_VAULT_SKIP
def test_real_vault_code_graph_ranks_first_on_spanish_phrasing() -> None:
    """D015 route 1: ranks first even when confidence stays low (D114)."""
    result = route_skills(
        "quién llama a la función dispatch dentro del repo",
        load_skill_catalog(REAL_VAULT),
    )
    assert result.candidates and result.candidates[0].name == "code-graph"


# ---------------------------------------------------------------------------
# D114: Spanish normalization / stemmer and anti-collision tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "forms",
    [
        (
            "compáralas",
            "comparar",
            "comparando",
            "comparación",
            "compararlo",
        ),
        (
            "investigaciones",
            "investigar",
            "investigan",
            "investigando",
            "investigación",
            "investigation",
            "investigations",
        ),
        (
            "revisar",
            "revisión",
            "revisiones",
            "revisando",
            "revísalo",
            "revisarlo",
        ),
        (
            "dependen",
            "dependencias",
            "dependencia",
            "depender",
            "dependiendo",
            "dependía",
        ),
        (
            "llaman",
            "llamar",
            "llamadas",
            "llamando",
            "llámalo",
        ),
        ("conectan", "conectar", "conectado"),
        ("opción", "opciones"),
        ("paralelo", "paralelos", "parallel"),
        ("especialista", "especialistas", "specialist", "specialists"),
        ("dependencies", "dependency"),
        ("queries", "query"),
    ],
    ids=[
        "comparar-family",
        "investigar-family",
        "revisar-family",
        "depender-family",
        "llamar-call-family",
        "conectar-family",
        "opcion-plural",
        "paralelo-parallel",
        "especialista-specialist",
        "english-ies-dependency",
        "english-ies-query",
    ],
)
def test_spanish_stemmer_maps_inflections_to_shared_stem(
    forms: tuple[str, ...],
) -> None:
    stems = {form: tokenize(form) for form in forms}
    assert all(len(tokens) == 1 for tokens in stems.values()), stems
    unique_stems = {tokens[0] for tokens in stems.values()}
    assert len(unique_stems) == 1, f"Expected shared stem, got {stems}"


@pytest.mark.parametrize(
    ("word_a", "word_b"),
    [
        ("colas", "colar"),
        ("casa", "caso"),
        ("casas", "casos"),
        ("paso", "pasa"),
        ("dato", "data"),
        ("modo", "moda"),
        ("nota", "noto"),
        ("mapa", "mapo"),
        ("auditoría", "auditor"),
        ("librería", "librero"),
        ("llamar", "llama"),
        ("cargo", "carga"),
        ("libro", "libra"),
        ("marcar", "marca"),
        ("banco", "banca"),
        ("plano", "plana"),
    ],
    ids=[
        "colas-vs-colar",
        "casa-vs-caso",
        "casas-vs-casos",
        "paso-vs-pasa",
        "dato-vs-data",
        "modo-vs-moda",
        "nota-vs-noto",
        "mapa-vs-mapo",
        "auditoria-vs-auditor",
        "libreria-vs-librero",
        "llamar-vs-llama",
        "cargo-vs-carga",
        "libro-vs-libra",
        "marcar-vs-marca",
        "banco-vs-banca",
        "plano-vs-plana",
    ],
)
def test_spanish_stemmer_avoids_short_and_false_collisions(
    word_a: str,
    word_b: str,
) -> None:
    assert tokenize(word_a) != tokenize(word_b)


@pytest.mark.parametrize(
    ("word_a", "word_b"),
    [
        ("instala", "instalar"),
        ("reinstala", "reinstalar"),
        ("intervalo", "interv"),
        ("converse", "conv"),
        ("universe", "univ"),
        ("container", "contain"),
        ("engineer", "engine"),
        ("linear", "line"),
        ("broken", "broker"),
        ("product", "production"),
        ("object", "objection"),
        ("extra", "extraer"),
    ],
)
def test_spanish_stemmer_preserves_plain_words(word_a: str, word_b: str) -> None:
    if word_a in ("instala", "reinstala"):
        assert tokenize(word_a) == [word_a]
    else:
        assert tokenize(word_a) != tokenize(word_b)


@pytest.mark.parametrize(
    ("plural", "singular"),
    [("errores", "error"), ("canales", "canal")],
)
def test_spanish_es_plural_after_consonant(plural: str, singular: str) -> None:
    assert tokenize(plural) == tokenize(singular)


def test_research_does_not_acquire_investigation_weight() -> None:
    assert tokenize("research") == ["research"]


@_REAL_VAULT_SKIP
def test_llama_animal_does_not_route_to_code_graph() -> None:
    result = route_skills("llama animal", load_skill_catalog(REAL_VAULT))
    assert result.decision == NO_MATCH


def test_veto_tokens_are_cached_when_catalog_loads(
    synthetic_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = load_skill_catalog(synthetic_vault)
    skill = next(s for s in catalog if s.name == "ci-pipeline-builder")
    assert skill.veto_tokens

    def fail_tokenize(*args: object, **kwargs: object) -> list[str]:
        raise AssertionError("veto phrase was tokenized during routing")

    monkeypatch.setattr(skill_router, "tokenize", fail_tokenize)
    assert skill_router.check_vetoes(
        skill, "please run local lint review", set(skill.veto_tokens[0])
    )


def test_direct_skill_record_still_checks_uncached_veto() -> None:
    skill = skill_router.SkillRecord(
        name="example", description="example", do_not_trigger=("local lint checks",)
    )
    assert skill_router.check_vetoes(
        skill, "please run local lint review", set(tokenize("local lint checks"))
    ) == ("local lint checks",)


@pytest.mark.parametrize(
    ("spanish", "english", "shared_token"),
    [
        ("investigación forense", "investigation forensics", "investig"),
        ("procesos paralelos", "parallel processes", "parallel"),
        ("especialistas clínicos", "clinical specialists", "specialist"),
    ],
)
def test_domain_neutral_cognates_in_independent_phrases(
    spanish: str, english: str, shared_token: str
) -> None:
    assert shared_token in tokenize(spanish)
    assert shared_token in tokenize(english)


def test_dormant_harvest_notices_keeps_browser_domain_detection(
    synthetic_vault: Path,
) -> None:
    _write_synthetic_ledger(
        synthetic_vault,
        [
            {
                "id": "test/IP-browser",
                "harvest_note": "vault/10_Specs/arquitectura/n.md",
                "repo": "org/browser-kit",
                "title": "Smoke de navegador",
                "status": "pending",
                "evidence": [],
                "notes": "",
                "trigger_when": ["browser"],
            }
        ],
    )
    notices = dormant_harvest_notices("verify browser rendering", synthetic_vault)
    assert notices == [
        "Harvest IPs dormidos para browser: test/IP-browser (Smoke de navegador)"
    ]
