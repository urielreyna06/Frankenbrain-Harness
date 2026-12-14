"""Free-tier request quota guard.

Running on ``:free`` models removes the dollar cost but not the ceiling.
OpenRouter caps free usage at 20 requests/minute and 1000/day for an account
that has bought credit at some point (50/day for one that never has).

The guard refuses **before** the request goes out. A limit you discover from a
429 is not a limit, it is a symptom -- and an autonomous loop that discovers it
that way burns its whole daily allowance finding out.

State lives in a JSON file outside the vault: this package never writes the
vault (SOUL P3). Since the audit (H08 / TD08) the guard is a hard ceiling, not
best-effort:

- **Atomic reserve**: :meth:`QuotaGuard.reserve` checks the ceilings and counts
  the request in one critical section under a cross-process file lock, so two
  processes cannot both pass ``check`` and then both ``record``.
- **UTC clock**: persisted timestamps are UTC epoch seconds, so the per-minute
  window survives a restart. A monotonic clock is meaningless after a reboot.
- **Fail explicit**: a corrupt, unreadable, or unwritable state file raises
  :class:`~errors.QuotaStateError` instead of silently resetting the count --
  a quota that cannot be verified must not pass the ceiling because its ledger
  disappeared.

``check()`` and ``record()`` remain as read-only / legacy helpers; enforcement
goes through :meth:`QuotaGuard.reserve`.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

try:  # pragma: no cover - import shim matching the rest of ``src``
    from src.file_lock import lock_exclusive, unlock
    from src.mi_orquestador.errors import QuotaExceeded, QuotaStateError
except ImportError:  # pragma: no cover
    from file_lock import lock_exclusive, unlock
    from mi_orquestador.errors import QuotaExceeded, QuotaStateError  # type: ignore[no-redef]

#: OpenRouter's free-tier burst ceiling.
PER_MINUTE_LIMIT = 20

#: Free-tier daily ceiling once the account has ever purchased credit. An
#: account that never has gets 50 -- override with OPENROUTER_DAILY_REQUESTS.
DAILY_LIMIT_DEFAULT = 1000

#: Environment override for the daily ceiling.
DAILY_LIMIT_ENV = "OPENROUTER_DAILY_REQUESTS"

_WINDOW_S = 60.0

#: Repo-local, gitignored. Deliberately not in the vault.
DEFAULT_STATE_PATH = Path(__file__).resolve().parents[2] / ".openrouter-quota.json"


def _daily_limit_from_env() -> int:
    raw = os.environ.get(DAILY_LIMIT_ENV, "").strip()
    if not raw:
        return DAILY_LIMIT_DEFAULT
    try:
        value = int(raw)
    except ValueError:
        return DAILY_LIMIT_DEFAULT
    return value if value > 0 else DAILY_LIMIT_DEFAULT


class QuotaGuard:
    """Counts requests against the per-minute and per-day free-tier ceilings."""

    def __init__(
        self,
        state_path: Path | None = None,
        daily_limit: int | None = None,
    ) -> None:
        self.state_path = Path(state_path) if state_path else DEFAULT_STATE_PATH
        self.daily_limit = (
            daily_limit if daily_limit is not None else _daily_limit_from_env()
        )
        self._count, self._recent = self._load()

    # --- state -----------------------------------------------------------

    @staticmethod
    def _today_utc(now: float | None) -> str:
        """UTC date for the clock ``now`` (or the real clock when None)."""
        if now is not None:
            return datetime.fromtimestamp(now, tz=timezone.utc).date().isoformat()
        return datetime.now(timezone.utc).date().isoformat()

    def _load(self, now: float | None = None) -> tuple[int, list[float]]:
        """Return ``(count, recent)`` from disk.

        A missing file is a fresh start. A corrupt or unreadable file raises
        :class:`QuotaStateError` -- fail explicit, never fail open. A date
        other than today (UTC) is a legitimate new-day reset, not a failure.
        """
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            if any(
                parent.exists() and not parent.is_dir()
                for parent in self.state_path.parents
            ):
                raise QuotaStateError(
                    f"cannot read quota state {self.state_path}: parent is not a directory"
                ) from exc
            return 0, []
        except (OSError, ValueError) as exc:
            raise QuotaStateError(
                f"cannot read quota state {self.state_path}: {exc}"
            ) from exc
        if not isinstance(payload, dict):
            raise QuotaStateError(f"quota state {self.state_path} is not a JSON object")
        if payload.get("date") != self._today_utc(now):
            return 0, []
        count = payload.get("count", 0)
        recent = payload.get("recent", [])
        if not isinstance(count, int) or not isinstance(recent, list):
            raise QuotaStateError(f"quota state {self.state_path} has invalid fields")
        return count, [float(t) for t in recent if isinstance(t, (int, float))]

    def _save(self, now: float | None = None) -> None:
        payload = {
            "date": self._today_utc(now),
            "count": self._count,
            "recent": self._recent[-PER_MINUTE_LIMIT:],
        }
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(payload), encoding="utf-8")
        except OSError as exc:
            raise QuotaStateError(
                f"cannot write quota state {self.state_path}: {exc}"
            ) from exc

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Cross-process writer lock on a sibling lock file.

        A kernel lock serializes processes sharing the state file, so the
        check-and-count critical section in :meth:`reserve` is atomic across
        processes, not just within one.
        """
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.state_path.with_suffix(self.state_path.suffix + ".lock")
        with open(lock_path, "a+") as handle:
            lock_exclusive(handle.fileno())
            try:
                yield
            finally:
                unlock(handle.fileno())

    def _refresh(self, now: float | None = None) -> None:
        """Re-read state from disk. Caller must hold the lock."""
        self._count, self._recent = self._load(now)

    # --- queries ---------------------------------------------------------

    @property
    def used_today(self) -> int:
        return self._count

    def used_this_minute(self, now: float | None = None) -> int:
        cutoff = (time.time() if now is None else now) - _WINDOW_S
        return sum(1 for t in self._recent if t > cutoff)

    def remaining_today(self) -> int:
        return max(0, self.daily_limit - self._count)

    # --- enforcement -----------------------------------------------------

    def _check_ceilings(self, now: float | None = None) -> None:
        """Raise :class:`QuotaExceeded` if this request would cross a ceiling."""
        if self._count >= self.daily_limit:
            raise QuotaExceeded(
                f"daily free-tier limit reached: {self._count}/{self.daily_limit} "
                f"requests. Resets at UTC midnight, or raise {DAILY_LIMIT_ENV}."
            )
        in_window = self.used_this_minute(now)
        if in_window >= PER_MINUTE_LIMIT:
            raise QuotaExceeded(
                f"per-minute free-tier limit reached: {in_window}/"
                f"{PER_MINUTE_LIMIT} requests in the last 60s. Wait and retry."
            )

    def reserve(self, now: float | None = None) -> None:
        """Atomically check the ceilings and count one request.

        The check and the count share one critical section under the
        cross-process lock, and the state is re-read from disk inside it, so a
        concurrent process's writes are never lost and never double-counted.
        Raises :class:`QuotaExceeded` *before* counting when a ceiling would be
        crossed, and :class:`QuotaStateError` when the ledger cannot be read or
        written.
        """
        with self._locked():
            self._refresh(now)
            self._check_ceilings(now)
            self._count += 1
            self._recent.append(time.time() if now is None else now)
            self._recent = self._recent[-PER_MINUTE_LIMIT:]
            self._save(now)

    def check(self, now: float | None = None) -> None:
        """Read-only ceiling check. Raises :class:`QuotaExceeded` if crossed.

        Kept for compatibility; enforcement goes through :meth:`reserve`, which
        is atomic. A check without a matching record is not a reservation.
        """
        self._check_ceilings(now)

    def record(self, now: float | None = None) -> None:
        """Count one request without a ceiling check.

        Kept for compatibility and for callers that already verified the
        ceiling separately. The count still happens under the lock so a legacy
        caller cannot lose updates to a concurrent process.
        """
        with self._locked():
            self._refresh(now)
            self._count += 1
            self._recent.append(time.time() if now is None else now)
            self._recent = self._recent[-PER_MINUTE_LIMIT:]
            self._save(now)
