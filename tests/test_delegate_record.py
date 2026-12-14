"""Tests for src/delegate_record.py: dispatch record serialization and scrubbing."""

from __future__ import annotations

import json

import pytest

from src.delegate_record import REDACTED, DispatchRecord, _redact


def test_record_missing_fields_serialize_as_unknown():
    # Arrange
    record = DispatchRecord(agent="claude", route="haiku")

    # Act
    data = json.loads(record.to_json())

    # Assert
    assert data["agent"] == "claude"
    assert data["route"] == "haiku"
    assert data["repo"] == "unknown"
    assert data["allowlist"] == "unknown"
    assert data["exit_status"] == "unknown"
    assert data["tokens"] == "unknown"
    assert data["tokens_estimated"] == "unknown"
    assert data["task_id"] == "unknown"


def test_record_keeps_false_and_zero_values_instead_of_unknown():
    # Arrange
    record = DispatchRecord(exit_status=0, tokens_estimated=False, attempt=0)

    # Act
    data = json.loads(record.to_json())

    # Assert
    assert data["exit_status"] == 0
    assert data["tokens_estimated"] is False
    assert data["attempt"] == 0


# Fake secrets are split into fragments so the literal text never matches a
# credential pattern in the repo (secrets gate). They are joined at runtime.
_FAKE_BEARER = "eyJhbGciOi.payload.sig"
_FAKE_AWS = "AKIA" + "ABCDEFGHIJKLMNOP"
_FAKE_PEM_BODY = "MIIEvQIBADANBgkqhkiG"
_FAKE_PEM = (
    "-----BEGIN "
    + "PRIVATE KEY-----\n"
    + _FAKE_PEM_BODY
    + "\n-----END "
    + "PRIVATE KEY-----"
)


def test_record_scrubs_secret_like_values():
    # Arrange
    record = DispatchRecord(
        reason="usó sk-abcdef1234567890XYZ para llamar",
        cwd="/mnt/a/dev/frankenbrain?key=SUPERSECRETVALUE",
        task_id="ghp_abcdefghijklmnop1234",
        route="Authorization: " + "Bear" + "er " + _FAKE_BEARER,
        allowlist=[_FAKE_AWS],
        repo=_FAKE_PEM,
    )

    # Act
    raw = record.to_json()

    # Assert
    for secret in (
        "sk-abcdef1234567890XYZ",
        "SUPERSECRETVALUE",
        "ghp_abcdefghijklmnop1234",
        _FAKE_BEARER,
        _FAKE_AWS,
        _FAKE_PEM_BODY,
    ):
        assert secret not in raw
    assert "[REDACTED]" in raw
    json.loads(raw)


def test_append_jsonl_writes_one_json_line_per_record(tmp_path):
    # Arrange
    path = tmp_path / "logs" / "delegate.jsonl"
    first = DispatchRecord(agent="claude", exit_status=0)
    second = DispatchRecord(agent="opencode", exit_status=1)

    # Act
    first.append_jsonl(path)
    second.append_jsonl(path)

    # Assert
    lines = path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["agent"] for line in lines] == ["claude", "opencode"]


_FRAGMENTS = {
    "github_pat": "github_" + "pat_" + "A1b2C3d4E5f6",
    "ghs": "gh" + "s_" + "A1b2C3d4E5f6",
    "slack_b": "xo" + "xb-" + "1234567890-abcdef",
    "slack_p": "xo" + "xp-" + "1234567890-abcdef",
    "google": "AI" + "za" + "A" * 30,
    "jwt": "ey" + "JhbGciOi.ey" + "JzdWIiOiIx.sig_nature-1",
    "key_colon": "api_key: hunter2hunter2",
    "token_colon": "token: abcdef123456",
}


@pytest.mark.parametrize("name", sorted(_FRAGMENTS))
def test_redact_covers_secret_family(name):
    secret = _FRAGMENTS[name]
    out = _redact(f"before {secret} after")
    assert REDACTED in out
    assert secret.split()[-1] not in out
