"""M5.4: Terminal contract registry tests.

Covers src/terminal_contracts.py — the closed registry that maps
string contract IDs to TerminalCompletionPolicy instances.
"""

from __future__ import annotations

import pytest

from src.ollama_bridge import (
    TerminalCompletionPolicy,
    _validate_terminal_completion_policy,
)
from src import terminal_contracts as tc


class TestRegistrySize:
    def test_registry_has_exactly_two_contracts(self):
        assert len(tc.TERMINAL_CONTRACTS) == 2

    def test_registry_keys_are_strings(self):
        for k in tc.TERMINAL_CONTRACTS:
            assert isinstance(k, str)


class TestResolveGraphNeighbors:
    def test_resolves(self):
        p = tc.resolve_terminal_contract("graph_neighbors_session_pack_v1")
        assert isinstance(p, TerminalCompletionPolicy)

    def test_tool(self):
        p = tc.resolve_terminal_contract("graph_neighbors_session_pack_v1")
        assert p.tool == "navi_query"

    def test_required_args(self):
        p = tc.resolve_terminal_contract("graph_neighbors_session_pack_v1")
        assert ("command", "neighbors") in p.required_args
        assert ("node", "00_System/session-pack.md") in p.required_args

    def test_require_item_count_true(self):
        p = tc.resolve_terminal_contract("graph_neighbors_session_pack_v1")
        assert p.require_item_count is True


class TestResolveReadVaultSpec:
    def test_resolves(self):
        p = tc.resolve_terminal_contract("read_vault_spec_summary_v1")
        assert isinstance(p, TerminalCompletionPolicy)

    def test_tool(self):
        p = tc.resolve_terminal_contract("read_vault_spec_summary_v1")
        assert p.tool == "read_note"

    def test_summary_true(self):
        p = tc.resolve_terminal_contract("read_vault_spec_summary_v1")
        assert ("summary", True) in p.required_args

    def test_require_item_count_false(self):
        p = tc.resolve_terminal_contract("read_vault_spec_summary_v1")
        assert p.require_item_count is False


class TestResolveUnknown:
    def test_unknown_id_raises_value_error(self):
        with pytest.raises(ValueError, match="unknown terminal contract"):
            tc.resolve_terminal_contract("nonexistent_contract_v1")

    def test_empty_string_raises(self):
        with pytest.raises(ValueError, match="unknown terminal contract"):
            tc.resolve_terminal_contract("")


class TestPoliciesValidate:
    def test_graph_policy_passes_validation(self):
        p = tc.resolve_terminal_contract("graph_neighbors_session_pack_v1")
        _validate_terminal_completion_policy(p)  # must not raise

    def test_read_policy_passes_validation(self):
        p = tc.resolve_terminal_contract("read_vault_spec_summary_v1")
        _validate_terminal_completion_policy(p)  # must not raise


class TestRuleIdsDeterministic:
    def test_graph_rule_id_stable(self):
        from src.ollama_bridge import _rule_id_canonical

        p = tc.resolve_terminal_contract("graph_neighbors_session_pack_v1")
        h1 = _rule_id_canonical(p)
        h2 = _rule_id_canonical(p)
        assert h1 == h2
        assert len(h1) == 64  # SHA-256 hex

    def test_read_rule_id_stable(self):
        from src.ollama_bridge import _rule_id_canonical

        p = tc.resolve_terminal_contract("read_vault_spec_summary_v1")
        h1 = _rule_id_canonical(p)
        h2 = _rule_id_canonical(p)
        assert h1 == h2
        assert len(h1) == 64

    def test_rule_ids_differ(self):
        from src.ollama_bridge import _rule_id_canonical

        g = _rule_id_canonical(
            tc.resolve_terminal_contract("graph_neighbors_session_pack_v1")
        )
        r = _rule_id_canonical(
            tc.resolve_terminal_contract("read_vault_spec_summary_v1")
        )
        assert g != r
