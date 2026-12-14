"""Static regression checks for Docker build-context exclusions."""

from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "pattern",
    (
        ".venv/",
        ".git/",
        "__pycache__/",
        "*.pyc",
        ".pytest_cache/",
        ".opencode/node_modules/",
        ".vscode/",
        ".idea/",
        ".env*",
        ".frankenbrain/",
        "*.tgz",
    ),
)
def test_dockerignore_keeps_required_exclusions(pattern: str) -> None:
    dockerignore = Path(__file__).resolve().parents[1] / ".dockerignore"
    patterns = {
        line.strip()
        for line in dockerignore.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }

    assert pattern in patterns


def test_dockerignore_keeps_vault_in_context() -> None:
    # The image runs the suite (CMD pytest) and bootstrap.sh; both read vault/.
    dockerignore = Path(__file__).resolve().parents[1] / ".dockerignore"
    lines = {
        line.strip() for line in dockerignore.read_text(encoding="utf-8").splitlines()
    }
    assert not {"vault", "vault/", "vault/**"} & lines
