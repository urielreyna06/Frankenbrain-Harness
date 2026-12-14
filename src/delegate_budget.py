"""Token budget guard for delegated attempts.

``Budget`` is immutable: ``charge`` returns a new instance. Every attempt,
including failed and retried ones, counts toward ``spent``. When the CLI does
not report token usage, the byte-based estimate is charged and the budget is
flagged ``estimated``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

BYTES_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """Estimate tokens as ceil(UTF-8 byte length / 4)."""
    byte_length = len(text.encode())
    return -(-byte_length // BYTES_PER_TOKEN)


@dataclass(frozen=True)
class Budget:
    """Token budget with an immutable ledger of charges.

    ``charges`` holds one ``(amount, failed)`` pair per attempt, in order.
    """

    limit: int
    spent: int = 0
    estimated: bool = False
    charges: tuple[tuple[int, bool], ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if self.limit <= 0:
            raise ValueError("budget limit must be positive")

    @property
    def remaining(self) -> int:
        return self.limit - self.spent

    def would_exceed(self, next_estimate: int) -> bool:
        return self.spent + next_estimate > self.limit

    def charge(
        self,
        estimate: int,
        reported: int | None = None,
        *,
        failed: bool = False,
    ) -> "Budget":
        amount = estimate if reported is None else reported
        return Budget(
            limit=self.limit,
            spent=self.spent + amount,
            estimated=self.estimated or reported is None,
            charges=self.charges + ((amount, failed),),
        )
