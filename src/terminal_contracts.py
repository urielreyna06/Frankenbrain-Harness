"""Closed registry of terminal READ contracts for Kaizen.

Each contract maps a string ID to a TerminalCompletionPolicy.  Only
contracts proven by real TC experiments are registered.  The registry
is a plain dict — no dynamic loading, no external input, no file I/O.
"""

from src.contracts import TerminalCompletionPolicy

# --- Registry ----------------------------------------------------------------

TERMINAL_CONTRACTS: dict[str, TerminalCompletionPolicy] = {
    "graph_neighbors_session_pack_v1": TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(
            ("command", "neighbors"),
            ("node", "00_System/session-pack.md"),
        ),
        min_output_bytes=1,
        require_item_count=True,
    ),
    "read_vault_spec_summary_v1": TerminalCompletionPolicy(
        tool="read_note",
        required_args=(
            ("path", "00_System/VAULT_SPEC.md"),
            ("summary", True),
        ),
        min_output_bytes=1,
        require_item_count=False,
    ),
}


# --- Resolver ----------------------------------------------------------------


def resolve_terminal_contract(contract_id: str) -> TerminalCompletionPolicy:
    """Return the policy for *contract_id*, or raise ValueError."""
    try:
        return TERMINAL_CONTRACTS[contract_id]
    except KeyError:
        raise ValueError(
            f"unknown terminal contract {contract_id!r}; "
            f"valid: {sorted(TERMINAL_CONTRACTS)}"
        ) from None
