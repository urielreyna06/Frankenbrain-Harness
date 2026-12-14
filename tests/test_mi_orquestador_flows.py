"""Tests for the high-level flows.

``revisar_spec`` is the first flow that joins both halves of the architecture:
it reads the vault through the existing bridge and sends the content to the
model chain. It reads, it never writes -- that boundary is the whole reason the
package can exist alongside the bridges without becoming a second authority
over the vault.
"""

import pytest

from src.mi_orquestador.flows import revisar_spec
from src.mi_orquestador.routes import TaskKind, route_for


class _FakeClient:
    """Records what it was asked, answers with a fixed string."""

    def __init__(self, answer="ok"):
        self.answer = answer
        self.calls = []
        self.chat = self

    @property
    def completions(self):
        return self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        message = type("M", (), {"content": self.answer})()
        choice = type("C", (), {"message": message})()
        usage = type("U", (), {"prompt_tokens": 7, "completion_tokens": 3})()
        return type(
            "R", (), {"choices": [choice], "usage": usage, "model": "x/y:free"}
        )()


class _NullRecorder:
    def record_request(self, kind):
        pass

    def record_response(self, kind, **kwargs):
        pass

    def record_failure(self, kind, **kwargs):
        pass


class _NullGuard:
    def check(self, now=None):
        pass

    def record(self, now=None):
        pass

    def reserve(self, now=None):
        pass


def _vault_with_note(tmp_path, body):
    (tmp_path / "10_Specs").mkdir(parents=True)
    (tmp_path / "10_Specs" / "spec-x.md").write_text(body, encoding="utf-8")
    return tmp_path


def test_revisar_spec_returns_the_model_answer(tmp_path):
    # Arrange
    vault = _vault_with_note(tmp_path, "# Spec X\n\nContrato de la cosa.\n")
    client = _FakeClient(answer="Falta el criterio de error.")

    # Act
    result = revisar_spec(
        "10_Specs/spec-x.md",
        vault=vault,
        client=client,
        recorder=_NullRecorder(),
        guard=_NullGuard(),
    )

    # Assert
    assert result == "Falta el criterio de error."


def test_the_note_content_reaches_the_prompt(tmp_path):
    # Arrange
    vault = _vault_with_note(tmp_path, "# Spec X\n\nContrato de la cosa.\n")
    client = _FakeClient()

    # Act
    revisar_spec(
        "10_Specs/spec-x.md",
        vault=vault,
        client=client,
        recorder=_NullRecorder(),
        guard=_NullGuard(),
    )

    # Assert
    sent = str(client.calls[0]["messages"])
    assert "Contrato de la cosa." in sent


def test_it_routes_through_the_revision_chain(tmp_path):
    # Arrange
    vault = _vault_with_note(tmp_path, "contenido")
    client = _FakeClient()

    # Act
    revisar_spec(
        "10_Specs/spec-x.md",
        vault=vault,
        client=client,
        recorder=_NullRecorder(),
        guard=_NullGuard(),
    )

    # Assert
    assert client.calls[0]["model"] == route_for(TaskKind.REVISION).model
    assert client.calls[0]["extra_body"]["models"] == list(
        route_for(TaskKind.REVISION).models
    )


def test_a_missing_note_raises_before_any_model_call(tmp_path):
    # Arrange -- spending a free-tier request to discover a typo is waste.
    vault = _vault_with_note(tmp_path, "contenido")
    client = _FakeClient()

    # Act / Assert
    with pytest.raises(FileNotFoundError):
        revisar_spec(
            "10_Specs/does-not-exist.md",
            vault=vault,
            client=client,
            recorder=_NullRecorder(),
            guard=_NullGuard(),
        )
    assert client.calls == []


def test_the_flow_writes_nothing_to_the_vault(tmp_path):
    # Arrange -- the boundary that keeps the bridges the only vault writer.
    vault = _vault_with_note(tmp_path, "contenido")
    before = sorted(p.relative_to(vault) for p in vault.rglob("*"))

    # Act
    revisar_spec(
        "10_Specs/spec-x.md",
        vault=vault,
        client=_FakeClient(),
        recorder=_NullRecorder(),
        guard=_NullGuard(),
    )

    # Assert
    assert sorted(p.relative_to(vault) for p in vault.rglob("*")) == before
