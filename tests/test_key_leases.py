"""Key-lease registry: metadata only, expired warning in `fbk status`."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src import key_leases, status
from src.secrets_gate import scan_text

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("FBK_STATE_DIR", str(tmp_path))
    return tmp_path


def test_registry_lives_in_state_dir_and_holds_no_secret(state: Path) -> None:
    key_leases.add_lease(
        "OPENAI_API_KEY", timedelta(hours=4), "lane api_key= x", now=NOW
    )
    key_leases.add_lease("GITHUB_TOKEN", timedelta(hours=1), "ci", now=NOW)
    path = state / key_leases.REGISTRY_NAME
    assert path == key_leases.registry_path()
    assert scan_text(path.read_text(encoding="utf-8"), str(path)) == []


def test_value_in_used_in_is_refused_and_nothing_written(state: Path) -> None:
    leaked = 'api_key = "' + "k3y" * 8 + '"'
    with pytest.raises(ValueError):
        key_leases.add_lease("MY_KEY", timedelta(hours=1), leaked, now=NOW)
    assert not (state / key_leases.REGISTRY_NAME).exists()


def test_a_value_is_not_accepted_as_a_name() -> None:
    with pytest.raises(ValueError):
        key_leases.add_lease("sk-" + "a" * 30, timedelta(hours=1), now=NOW)


def test_expired_listed_revoked_and_active_not() -> None:
    key_leases.add_lease("OLD_KEY", timedelta(hours=1), now=NOW - timedelta(hours=3))
    key_leases.add_lease("GONE_KEY", timedelta(hours=1), now=NOW - timedelta(hours=3))
    key_leases.add_lease("LIVE_KEY", timedelta(hours=5), now=NOW)
    assert key_leases.revoke_lease("GONE_KEY")
    names = [e["name"] for e in key_leases.expired_leases(now=NOW)]
    assert names == ["OLD_KEY"]


def test_status_warns_only_when_expired(tmp_path: Path) -> None:
    assert status._check_key_leases() is None
    key_leases.add_lease("LIVE_KEY", timedelta(hours=5))
    assert status._check_key_leases() is None
    key_leases.add_lease("OLD_KEY", timedelta(hours=1), now=NOW - timedelta(days=1))
    check = status._check_key_leases()
    assert check is not None and not check.ok
    assert "OLD_KEY" in check.detail and "LIVE_KEY" not in check.detail
    assert "key-leases" in [
        c.name for c in status.collect_checks(vault=None, root=tmp_path)
    ]


def test_cli_roundtrip(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        key_leases.main(["add", "TMP_KEY", "--ttl-hours", "2", "--used-in", "x"]) == 0
    )
    assert key_leases.main(["list"]) == 0
    assert "TMP_KEY  active" in capsys.readouterr().out
    assert key_leases.main(["revoke", "TMP_KEY"]) == 0
    assert key_leases.main(["revoke", "TMP_KEY"]) == 1
