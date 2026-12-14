"""Immutable policy and write destination values for lane hard stops."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Policy:
    rules: tuple[dict[str, Any], ...]
    allowed_write_roots: tuple[str, ...] = ()

    def __len__(self):
        return len(self.rules)

    def __getitem__(self, index):
        return self.rules[index]


@dataclass(frozen=True)
class WriteDestination:
    path: str
    cwd: Path | None
