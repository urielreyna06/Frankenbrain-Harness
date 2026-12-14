"""Static guard against removing or shadowing OpenCode's vault edit denies."""

from pathlib import Path

import pytest
import yaml

BUILD_AGENT = Path(__file__).resolve().parents[1] / ".opencode" / "agent" / "build.md"


@pytest.mark.parametrize("pattern", ["vault/**"])
def test_opencode_vault_edit_deny_follows_catch_all(pattern):
    text = BUILD_AGENT.read_text(encoding="utf-8")
    opening, frontmatter, _ = text.split("---", 2)
    assert opening == ""
    edit_rules = yaml.safe_load(frontmatter)["permission"]["edit"]

    assert edit_rules.get(pattern) == "deny"
    assert edit_rules["*"] == "ask"
    # OpenCode uses the last matching rule; no later ask/allow may shadow deny.
    patterns = list(edit_rules)
    assert patterns.index("*") < patterns.index(pattern)
    assert all(value == "deny" for value in list(edit_rules.values())[1:])
