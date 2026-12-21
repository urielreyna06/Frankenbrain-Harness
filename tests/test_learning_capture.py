"""Tests for src.learning_capture. Ollama is never called for real."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
import urllib.error
from pathlib import Path

import pytest

from src import learning_capture as lc

FAKE_KEY = "sk-" + "a1b2c3d4e5f6g7h8i9j0k1l2m3"  # secrets-gate: allow


def _line(kind: str, content) -> str:
    return json.dumps({"type": kind, "message": {"role": kind, "content": content}})


def _write_transcript(path: Path, extra: list[str] | None = None) -> Path:
    lines = [
        _line("user", "<system-reminder>siempre usa black</system-reminder>"),
        _line("assistant", [{"type": "text", "text": "Voy a editar el archivo."}]),
        _line(
            "user",
            "Ya te dije otra vez que nunca toques el vault desde el worktree.",
        ),
        _line(
            "user",
            [{"type": "tool_result", "content": "siempre nunca otra vez"}],
        ),
        _line("user", "<pasted_content>nunca otra vez</pasted_content>"),
        _line("user", "hola, ¿cómo vas?"),
        _line(
            "user", "ya te dije otra vez que nunca toques el vault desde el worktree"
        ),
    ]
    lines.extend(extra or [])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("FBK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("FBK_LESSON_STORE", str(tmp_path / "lessons" / "store.json"))
    monkeypatch.setattr(lc, "known_texts", lambda: [])
    monkeypatch.setattr(lc, "_run_ci_gate", lambda vault: None)
    return tmp_path


def _no_ollama(*_a, **_k):
    raise urllib.error.URLError("connection refused")


def test_extract_ignores_noise_and_dedupes(tmp_path):
    frags = lc.extract_fragments(_write_transcript(tmp_path / "t.jsonl"))
    assert len(frags) == 1
    assert "nunca toques el vault" in frags[0]["texto"]
    assert frags[0]["asistente"] == "Voy a editar el archivo."
    assert frags[0]["line"] == 3


def test_extract_matches_accentless_preferences(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text(
        _line("user", "De ahora en adelante quiero que respondas corto") + "\n",
        encoding="utf-8",
    )
    assert len(lc.extract_fragments(path)) == 1


def test_without_ollama_stores_fragments_without_rule(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    transcript = _write_transcript(tmp_path / "t.jsonl")
    counts = lc.capture(transcript, "s1", "qwen3:1.7b")
    assert counts["written"] == 1
    entry = lc.read_inbox()[0]
    assert entry["regla"] is None
    assert entry["model"] is None
    assert entry["stage"] == "observation"
    assert entry["status"] == "pending"
    assert entry["evidence_ref"].endswith("t.jsonl:3")


def test_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    transcript = _write_transcript(tmp_path / "t.jsonl")
    lc.capture(transcript, "s1", "m")
    again = lc.capture(transcript, "s1", "m")
    assert again["written"] == 0
    assert len(lc.read_inbox()) == 1


def test_dedupe_against_known_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    monkeypatch.setattr(
        lc,
        "known_texts",
        lambda: ["Nunca toques el vault desde el worktree, ya te dije otra vez"],
    )
    counts = lc.capture(_write_transcript(tmp_path / "t.jsonl"), "s1", "m")
    assert counts["written"] == 0
    assert counts["skipped"] == 1


def _model_reply(cita: str) -> str:
    return json.dumps(
        {
            "candidatos": [
                {
                    "regla": "No modificar el vault desde un worktree.",
                    "porque": "El operador lo repitió.",
                    "cita": cita,
                    "tipo": "feedback",
                },
                {
                    "regla": "Inventada",
                    "porque": "x",
                    "cita": "frase que nadie dijo jamás",
                    "tipo": "feedback",
                },
                {"regla": "tipo malo", "porque": "x", "cita": "y", "tipo": "otro"},
            ]
        }
    )


def test_model_output_validated_and_citation_checked(tmp_path, monkeypatch):
    reply = "<think>razono</think>" + _model_reply("nunca toques el vault")
    monkeypatch.setattr(
        lc, "_post_chat", lambda payload, timeout: {"message": {"content": reply}}
    )
    counts = lc.capture(_write_transcript(tmp_path / "t.jsonl"), "s1", "qwen3:1.7b")
    assert counts["written"] == 1
    entry = lc.read_inbox()[0]
    assert entry["regla"] == "No modificar el vault desde un worktree."
    assert entry["tipo"] == "feedback"
    assert entry["model"] == "qwen3:1.7b"


def test_invalid_model_json_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(
        lc,
        "_post_chat",
        lambda payload, timeout: {"message": {"content": '{"nope": 1}'}},
    )
    lc.capture(_write_transcript(tmp_path / "t.jsonl"), "s1", "m")
    assert lc.read_inbox()[0]["regla"] is None


def test_parse_candidates_schema():
    assert lc.parse_candidates("not json") is None
    assert lc.parse_candidates('{"candidatos": "x"}') is None
    assert lc.parse_candidates('{"candidatos": []}') == []


def test_think_flag_retried_without_on_400(monkeypatch):
    calls: list[dict] = []

    def fake(payload, timeout):
        calls.append(dict(payload))
        if "think" in payload:
            raise urllib.error.HTTPError("u", 400, "no think", None, None)
        return {"message": {"content": '{"candidatos": []}'}}

    monkeypatch.setattr(lc, "_post_chat", fake)
    assert lc.call_ollama("m", "p") == '{"candidatos": []}'
    assert "think" in calls[0] and "think" not in calls[1]


def test_secret_is_redacted_in_inbox(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    path = tmp_path / "t.jsonl"
    path.write_text(
        _line("user", f"Nunca uses esta clave {FAKE_KEY} en el repo") + "\n",
        encoding="utf-8",
    )
    lc.capture(path, "s1", "m")
    raw = lc.inbox_path().read_text(encoding="utf-8")
    assert FAKE_KEY not in raw
    assert "[REDACTED]" in raw


def test_mark_and_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    transcript = _write_transcript(tmp_path / "t.jsonl")
    assert lc.main(["--transcript", str(transcript)]) == 0
    capsys.readouterr()
    assert lc.main(["--count"]) == 0
    assert capsys.readouterr().out.strip() == "1"
    entry_id = lc.read_inbox()[0]["id"]
    assert lc.main(["--mark", entry_id, "bogus"]) == 2
    assert lc.main(["--mark", "nope", "accepted"]) == 1
    assert lc.main(["--mark", entry_id, "accepted"]) == 0
    assert lc.read_inbox()[0]["status"] == "accepted"
    assert lc.pending() == []
    capsys.readouterr()
    assert lc.main(["--list"]) == 0
    assert capsys.readouterr().out == ""


def test_augment_hook_output(tmp_path, monkeypatch):
    payload = json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": "x",
            }
        }
    )
    assert lc.augment_hook_output(payload) == payload  # nothing pending
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    lc.capture(_write_transcript(tmp_path / "t.jsonl"), "s1", "m")
    out = json.loads(lc.augment_hook_output(payload))
    context = out["hookSpecificOutput"]["additionalContext"]
    assert "Aprendizajes pendientes de revisión: 1" in context
    assert context.startswith("x")
    assert lc.augment_hook_output("garbage") == "garbage"


def test_never_touches_memory_or_vault(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    lc.capture(_write_transcript(tmp_path / "t.jsonl"), "s1", "m")
    written = {p.name for p in (tmp_path / "state").iterdir()}
    assert written == {lc.INBOX_NAME}


def test_extract_ignores_compaction_summary(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text(
        _line(
            "user",
            "This session is being continued from a previous conversation. "
            "El usuario dijo siempre usa black y nunca toques el vault.",
        )
        + "\n",
        encoding="utf-8",
    )
    assert lc.extract_fragments(path) == []


FRAGS = [{"texto": "Ya te dije que nunca toques el vault", "asistente": "", "line": 4}]


def _propose_with_quote(monkeypatch, cita: str):
    reply = json.dumps(
        {
            "candidatos": [
                {"regla": "R", "porque": "P", "cita": cita, "tipo": "feedback"}
            ]
        }
    )
    monkeypatch.setattr(
        lc, "_post_chat", lambda payload, timeout: {"message": {"content": reply}}
    )
    return lc.propose(FRAGS, "m")


def test_quote_with_turn_label_is_accepted(monkeypatch):
    label = lc._LABEL_FORMAT.format(number=3)
    out = _propose_with_quote(monkeypatch, f"{label} nunca toques el vault")
    assert out is not None and len(out) == 1
    assert out[0]["cita"] == "nunca toques el vault"  # label not stored
    assert out[0]["line"] == 4
    curly = _propose_with_quote(monkeypatch, f"“{label} nunca toques el vault”")
    assert curly is not None and len(curly) == 1


def test_invented_quote_with_label_is_rejected(monkeypatch):
    label = lc._LABEL_FORMAT.format(number=1)
    assert _propose_with_quote(monkeypatch, f"{label} borra todo el repo") == []


def test_quote_with_different_spacing_is_accepted(monkeypatch):
    out = _propose_with_quote(
        monkeypatch, "  Ya te dije   que\nnunca toques  el vault "
    )
    assert out is not None and len(out) == 1


def test_prompt_label_matches_stripper():
    prompt = lc._build_prompt(FRAGS)
    assert lc.strip_turn_label(prompt.split("\n")[0]) == FRAGS[0]["texto"]


# --- dedupe against earlier decisions ---------------------------------------

PDF_QUOTE = "ok ahora revisa de nuevo los pdf del informe y dime si falta algo"


def _one_turn(path: Path, text: str) -> Path:
    path.write_text(_line("user", text) + "\n", encoding="utf-8")
    return path


def _seed(status: str, cita: str, entry_id: str = "old") -> None:
    target = lc.inbox_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    entry = {"id": entry_id, "session_id": "old", "status": status, "cita": cita}
    target.write_text(json.dumps(entry) + "\n", encoding="utf-8")


@pytest.mark.parametrize("status", ["accepted", "rejected", "pending"])
def test_skips_quote_already_decided_in_other_session(tmp_path, monkeypatch, status):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    _seed(
        status, "“Ok, ahora revisa de nuevo los PDF del informe y dime si falta algo”"
    )
    transcript = _one_turn(tmp_path / "t.jsonl", PDF_QUOTE)
    counts = lc.capture(transcript, "new-session", "m")
    assert counts["written"] == 0
    assert counts["skipped_decided"] == 1
    assert len(lc.read_inbox()) == 1


def test_skips_when_one_quote_contains_the_other(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    _seed("rejected", "revisa de nuevo los pdf del informe")
    transcript = _one_turn(tmp_path / "t.jsonl", PDF_QUOTE)
    assert lc.capture(transcript, "s2", "m")["skipped_decided"] == 1


def test_repeat_in_new_session_becomes_draft_and_preserves_other_lines(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    first = _one_turn(tmp_path / "first.jsonl", PDF_QUOTE)
    lc.capture(first, "s1", "m")
    target = lc.inbox_path()
    untouched = '{ "id": "unrelated", "status": "pending" }\n'
    target.write_text(target.read_text(encoding="utf-8") + untouched, encoding="utf-8")

    counts = lc.capture(_one_turn(tmp_path / "second.jsonl", PDF_QUOTE), "s2", "m")

    assert counts["written"] == 0
    entry = lc.read_inbox()[0]
    assert entry["repeats"] == 1
    assert entry["seen_sessions"] == ["s1", "s2"]
    assert entry["stage"] == "draft"
    assert target.read_text(encoding="utf-8").endswith(untouched)


def test_repeat_matches_prior_entry_without_status(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    target = lc.inbox_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {
                "id": "old",
                "session_id": "s1",
                "stage": "observation",
                "cita": PDF_QUOTE,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    lc.capture(_one_turn(tmp_path / "t.jsonl", PDF_QUOTE), "s2", "m")
    entry = lc.read_inbox()[0]
    assert entry["repeats"] == 1
    assert entry["stage"] == "draft"


def test_repeat_in_same_session_does_not_add_session(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    lc.capture(_one_turn(tmp_path / "first.jsonl", PDF_QUOTE), "s1", "m")
    second = tmp_path / "second.jsonl"
    second.write_text(
        _line("assistant", "Entendido") + "\n" + _line("user", PDF_QUOTE) + "\n",
        encoding="utf-8",
    )
    lc.capture(second, "s1", "m")
    entry = lc.read_inbox()[0]
    assert entry.get("repeats", 0) == 0
    assert entry["seen_sessions"] == ["s1"]
    assert entry["stage"] == "observation"


def test_repeat_in_second_session_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    lc.capture(_one_turn(tmp_path / "first.jsonl", PDF_QUOTE), "s1", "m")
    second = _one_turn(tmp_path / "second.jsonl", PDF_QUOTE)
    lc.capture(second, "s2", "m")
    lc.capture(second, "s2", "m")
    entry = lc.read_inbox()[0]
    assert entry["repeats"] == 1
    assert entry["seen_sessions"] == ["s1", "s2"]


@pytest.mark.parametrize("status", ["pending", None])
def test_matching_entry_without_id_is_skipped(tmp_path, monkeypatch, status):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    target = lc.inbox_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    original = {"session_id": "old", "cita": PDF_QUOTE}
    if status is not None:
        original["status"] = status
    target.write_text(json.dumps(original) + "\n", encoding="utf-8")
    counts = lc.capture(_one_turn(tmp_path / "t.jsonl", PDF_QUOTE), "s2", "m")
    assert counts["written"] == 0
    assert target.read_text(encoding="utf-8") == json.dumps(original) + "\n"


@pytest.mark.parametrize("operation", ["capture", "mark"])
def test_busy_inbox_lock_does_not_write_or_crash(tmp_path, monkeypatch, operation):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    monkeypatch.setattr(lc, "LOCK_TIMEOUT_SECONDS", 0)
    _seed("pending", PDF_QUOTE)
    target = lc.inbox_path()
    before = target.read_bytes()
    lock = target.with_name(target.name + ".lock")
    lock.write_text("held", encoding="utf-8")

    if operation == "capture":
        result = lc.capture(_one_turn(tmp_path / "t.jsonl", PDF_QUOTE), "s2", "m")
        assert result["written"] == 0
    else:
        assert lc.mark("old", "accepted") is False

    assert target.read_bytes() == before
    assert lock.read_text(encoding="utf-8") == "held"


def test_mark_rewrites_only_matching_line_and_releases_lock():
    _seed("pending", PDF_QUOTE)
    target = lc.inbox_path()
    untouched = b"not json\n"
    target.write_bytes(target.read_bytes() + untouched)
    target.chmod(0o600)
    original_mode = stat.S_IMODE(target.stat().st_mode)

    assert lc.mark("old", "accepted") is True

    assert lc.read_inbox()[0]["status"] == "accepted"
    assert target.read_bytes().endswith(untouched)
    assert stat.S_IMODE(target.stat().st_mode) == original_mode
    assert not target.with_name(target.name + ".lock").exists()


def test_rejected_repeat_does_not_change_entry(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    _seed("rejected", PDF_QUOTE)
    before = lc.inbox_path().read_bytes()
    lc.capture(_one_turn(tmp_path / "t.jsonl", PDF_QUOTE), "s2", "m")
    assert lc.inbox_path().read_bytes() == before


def test_short_quote_does_not_count_repeat(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    quote = "siempre usa black"
    lc.capture(_one_turn(tmp_path / "first.jsonl", quote), "s1", "m")
    before = lc.inbox_path().read_bytes()
    lc.capture(_one_turn(tmp_path / "second.jsonl", quote), "s2", "m")
    assert lc.inbox_path().read_bytes() == before


def test_short_original_quote_does_not_count_longer_match(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    _seed("pending", "siempre usa git hoy")
    before = lc.inbox_path().read_bytes()
    lc.capture(
        _one_turn(tmp_path / "t.jsonl", "siempre usa git hoy para revisar"),
        "s2",
        "m",
    )
    assert lc.inbox_path().read_bytes() == before


def test_drafts_lists_only_draft_entries(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    lc.capture(_one_turn(tmp_path / "first.jsonl", PDF_QUOTE), "s1", "m")
    lc.capture(_one_turn(tmp_path / "second.jsonl", PDF_QUOTE), "s2", "m")
    with lc.inbox_path().open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps({"id": "other", "status": "pending", "cita": "otra cita"}) + "\n"
        )
    assert lc.main(["--drafts"]) == 0
    drafts = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(drafts) == 1
    assert drafts[0]["stage"] == "draft"
    assert drafts[0]["cita"] == PDF_QUOTE


def test_different_quote_is_not_skipped_as_decided(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    _seed("rejected", "ok ahora revisa los pdf del informe")
    transcript = _one_turn(
        tmp_path / "t.jsonl", "Nunca toques el vault desde el worktree, ya te dije"
    )
    counts = lc.capture(transcript, "s2", "m")
    assert counts["written"] == 1
    assert counts["skipped_decided"] == 0


def test_short_quotes_only_match_when_equal():
    assert lc.same_quote("nunca otra vez", "Nunca otra vez!")
    assert not lc.same_quote("nunca otra vez", "nunca toques otra vez el vault")


def test_model_quote_with_label_matches_decided(tmp_path, monkeypatch):
    _seed("rejected", PDF_QUOTE)
    label = lc._LABEL_FORMAT.format(number=1)
    reply = json.dumps(
        {
            "candidatos": [
                {
                    "regla": "Revisar los PDF dos veces.",
                    "porque": "p",
                    "cita": f"{label} {PDF_QUOTE}",
                    "tipo": "feedback",
                }
            ]
        }
    )
    monkeypatch.setattr(
        lc, "_post_chat", lambda payload, timeout: {"message": {"content": reply}}
    )
    transcript = _one_turn(tmp_path / "t.jsonl", PDF_QUOTE)
    assert lc.capture(transcript, "s2", "m")["skipped_decided"] == 1


# --- dedupe against memory notes --------------------------------------------

MEMORY_LINE = (
    "- [Informes académicos sintéticos](feedback-informes.md) — 8–19 págs.; "
    "intro sola, desarrollo corrido, conclusión y referencias en pág. nueva; "
    "sin títulos sueltos; PDF fuera del ZIP"
)


def test_known_texts_adds_clauses_without_link_targets(tmp_path, monkeypatch):
    memory = tmp_path / "home" / ".claude" / "projects" / "p" / "memory"
    memory.mkdir(parents=True)
    (memory / "MEMORY.md").write_text(MEMORY_LINE + "\n", encoding="utf-8")
    monkeypatch.undo()  # drop the autouse stub of known_texts
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    texts = lc.known_texts()
    assert MEMORY_LINE in texts
    assert "PDF fuera del ZIP" in texts
    assert not any("feedback-informes.md" in t for t in texts[1:])


def test_rule_already_in_memory_clause_is_skipped(tmp_path, monkeypatch):
    clauses = ["sin títulos sueltos", "PDF fuera del ZIP", MEMORY_LINE]
    monkeypatch.setattr(lc, "known_texts", lambda: clauses)
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    transcript = _one_turn(
        tmp_path / "t.jsonl",
        "Siempre deja el PDF fuera del ZIP de entregables, ya te dije",
    )
    counts = lc.capture(transcript, "s1", "m")
    assert counts["written"] == 0
    assert counts["skipped"] == 1


def test_unrelated_rule_survives_memory_clauses(tmp_path, monkeypatch):
    monkeypatch.setattr(
        lc, "known_texts", lambda: ["PDF fuera del ZIP", "sin títulos sueltos"]
    )
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    transcript = _one_turn(
        tmp_path / "t.jsonl", "Siempre usa black antes de hacer commit en el repo"
    )
    assert lc.capture(transcript, "s1", "m")["written"] == 1


def test_partial_overlap_with_clause_is_not_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "known_texts", lambda: ["PDF fuera del ZIP"])
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    transcript = _one_turn(
        tmp_path / "t.jsonl", "Siempre exporta el informe a PDF con la plantilla"
    )
    assert lc.capture(transcript, "s1", "m")["written"] == 1


# --- IP-1: seeded secrets never reach the inbox or the log ------------------

# Real shapes, fake bodies. Built by concatenation so the repo itself stays clean.
SEEDED = {
    "openrouter": "sk-or-v1-" + "0123456789abcdef" * 4,
    "github": "ghp_" + "A1b2C3d4E5f6G7h8I9j0" * 2,
    "anthropic": "sk-ant-api03-" + "Zy9Xw8Vu7Ts6Rq5Po4Nm3Lk2" * 2,
    "aws": "AKIA" + "IOSFODNN7EXAMPLQ",
    "jwt": "eyJhbGciOiJIUzI1NiJ9."
    + "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
    + "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV",
}


def _secret_transcript(tmp_path: Path) -> Path:
    text = "Nunca pegues " + " ".join(SEEDED.values()) + " en el repo, ya te dije"
    return _one_turn(tmp_path / "t.jsonl", text)


def _secret_reply() -> str:
    leaky = "Nunca pegues " + " ".join(SEEDED.values())
    return json.dumps(
        {
            "candidatos": [
                {
                    "regla": f"No pegar claves como {SEEDED['github']} en el repo.",
                    "porque": f"Se filtró {SEEDED['aws']} antes.",
                    "cita": leaky,
                    "tipo": "feedback",
                }
            ]
        }
    )


@pytest.mark.parametrize("with_model", [False, True])
def test_seeded_secrets_never_reach_inbox_or_log(
    tmp_path, monkeypatch, capsys, with_model
):
    reply = _secret_reply()
    if with_model:
        monkeypatch.setattr(
            lc, "_post_chat", lambda payload, timeout: {"message": {"content": reply}}
        )
    else:
        monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    transcript = _secret_transcript(tmp_path)
    assert lc.main(["--transcript", str(transcript)]) == 0
    captured = capsys.readouterr()
    inbox = lc.inbox_path().read_text(encoding="utf-8")
    assert lc.read_inbox(), "the candidate must still be written, redacted"
    for name, secret in SEEDED.items():
        assert secret not in inbox, name
        assert secret not in captured.out + captured.err, name
        assert secret[:16] not in inbox, name
    assert lc.REDACTED in inbox


def test_redactor_failure_is_loud_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)

    def boom(_text: str) -> str:
        raise RuntimeError("redactor unavailable")

    monkeypatch.setattr(lc, "redact", boom)
    with pytest.raises(RuntimeError, match="redactor unavailable"):
        lc.capture(_secret_transcript(tmp_path), "s1", "m")
    assert not lc.inbox_path().exists()


def test_cli_redactor_failure_propagates(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)

    def boom(_text: str) -> str:
        raise ValueError("no redact")

    monkeypatch.setattr(lc, "redact", boom)
    with pytest.raises(ValueError):
        lc.main(["--transcript", str(_secret_transcript(tmp_path))])
    assert not lc.inbox_path().exists()


def _stale(lock: Path) -> None:
    lock.write_text("dead", encoding="utf-8")
    old = time.time() - 3600
    os.utime(lock, (old, old))


@pytest.mark.parametrize("operation", ["capture", "mark"])
def test_stale_lock_is_removed_and_operation_succeeds(tmp_path, monkeypatch, operation):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    monkeypatch.setattr(lc, "LOCK_TIMEOUT_SECONDS", 0)
    _seed("pending", PDF_QUOTE)
    lock = lc.inbox_path().with_name(lc.inbox_path().name + ".lock")
    _stale(lock)
    if operation == "capture":
        result = lc.capture(_one_turn(tmp_path / "t.jsonl", PDF_QUOTE), "s2", "m")
        assert "locked" not in result
    else:
        assert lc.mark("old", "accepted") is True
    assert not lock.exists()


def test_busy_capture_reports_locked_and_warns(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(lc, "_post_chat", _no_ollama)
    monkeypatch.setattr(lc, "LOCK_TIMEOUT_SECONDS", 0)
    _seed("pending", PDF_QUOTE)
    lock = lc.inbox_path().with_name(lc.inbox_path().name + ".lock")
    lock.write_text("held", encoding="utf-8")
    result = lc.capture(_one_turn(tmp_path / "t.jsonl", PDF_QUOTE), "s2", "m")
    assert result["locked"] == 1 and result["written"] == 0
    assert "inbox ocupado" in capsys.readouterr().err


def test_mark_cli_distinguishes_locked_from_missing(monkeypatch, capsys):
    monkeypatch.setattr(lc, "LOCK_TIMEOUT_SECONDS", 0)
    _seed("pending", PDF_QUOTE)
    assert lc.main(["--mark", "nope", "accepted"]) == 1
    assert "id not found: nope" in capsys.readouterr().err
    lock = lc.inbox_path().with_name(lc.inbox_path().name + ".lock")
    lock.write_text("held", encoding="utf-8")
    assert lc.main(["--mark", "old", "accepted"]) == 1
    err = capsys.readouterr().err
    assert "inbox ocupado" in err and "id not found" not in err


def _seed_entries(*entries: dict) -> None:
    target = lc.inbox_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")


def _draft(entry_id: str = "d1", **extra) -> dict:
    return {
        "id": entry_id,
        "stage": "draft",
        "status": "pending",
        "regla": None,
        "cita": "siempre corre los tests antes de commitear",
        "evidence_ref": "t.jsonl:3",
        **extra,
    }


def test_promote_drafts_advances_to_rule_candidate_only(capsys):
    from src import lesson_memory as lm

    _seed_entries(
        _draft("d1", regla="Correr tests antes de commit"),
        _draft("d2"),
        _draft("d3", status="rejected"),
        {"id": "o1", "stage": "observation", "status": "pending", "cita": "x"},
    )
    assert lc.main(["--promote-drafts"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary == {"promoted": 2, "skipped": 1, "ids": ["d1", "d2"]}
    by_id = {e["id"]: e for e in lc.read_inbox()}
    assert by_id["d1"]["stage"] == "rule_candidate" and by_id["d1"]["promoted_at"]
    assert by_id["d3"]["stage"] == "draft" and "promoted_at" not in by_id["d3"]
    assert by_id["o1"]["stage"] == "observation"
    store = lm.load_store(lc.lesson_store_path())
    lm.validate_store(store)
    stages = {r.stage for r in store.records}
    assert "rule_candidate" in stages and "core_rule" not in stages
    top = next(r for r in store.records if r.stage == "rule_candidate")
    assert top.body in ("Correr tests antes de commit", _draft()["cita"])
    root = next(r for r in store.records if r.stage == "observation")
    assert "inbox:d1" in root.evidence_refs or "inbox:d2" in root.evidence_refs
    assert len(store.records) == 12  # 6 stages x 2 drafts


def test_promote_drafts_is_idempotent_and_recovers_from_store_only(capsys):
    from src import lesson_memory as lm

    _seed_entries(_draft("d1"))
    assert lc.main(["--promote-drafts"]) == 0
    capsys.readouterr()
    size = len(lm.load_store(lc.lesson_store_path()).records)
    assert lc.main(["--promote-drafts"]) == 0
    assert json.loads(capsys.readouterr().out)["promoted"] == 0
    assert len(lm.load_store(lc.lesson_store_path()).records) == size
    # Crash between store write and inbox rewrite: draft again, store complete.
    _seed_entries(_draft("d1"))
    assert lc.main(["--promote-drafts"]) == 0
    assert json.loads(capsys.readouterr().out)["ids"] == ["d1"]
    assert len(lm.load_store(lc.lesson_store_path()).records) == size
    assert lc.read_inbox()[0]["stage"] == "rule_candidate"


def test_promote_drafts_busy_lock_writes_nothing(monkeypatch, capsys):
    monkeypatch.setattr(lc, "LOCK_TIMEOUT_SECONDS", 0)
    _seed_entries(_draft("d1"))
    lock = lc.inbox_path().with_name(lc.inbox_path().name + ".lock")
    lock.write_text("held", encoding="utf-8")
    assert lc.main(["--promote-drafts"]) == 1
    assert "inbox ocupado" in capsys.readouterr().err
    assert not lc.lesson_store_path().exists()


def test_notice_mentions_drafts_and_new_promotions_once(capsys):
    payload = json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": "x",
            }
        }
    )
    _seed_entries(_draft("d1"), _draft("d2", cita="nunca borres el vault entero"))
    out = json.loads(lc.augment_hook_output(payload))
    context = out["hookSpecificOutput"]["additionalContext"]
    assert "Learnings: 2 draft(s), 0 auto-promovido(s)" in context
    lc.main(["--promote-drafts"])
    capsys.readouterr()
    first = json.loads(lc.augment_hook_output(payload))
    context = first["hookSpecificOutput"]["additionalContext"]
    assert "Learnings: 0 draft(s), 2 auto-promovido(s) a rule_candidate" in context
    assert "--mark <id> rejected" in context
    assert context.splitlines()[-1].isascii()
    assert "Learnings:" not in lc.augment_hook_output(payload)  # announced once


def test_reject_promoted_entry_discards_lesson_records(capsys):
    from src import lesson_memory as lm

    _seed_entries(_draft("d1"), _draft("d2", cita="nunca borres el vault entero"))
    lc.main(["--promote-drafts"])
    capsys.readouterr()
    assert lc.main(["--mark", "d1", "rejected"]) == 0
    assert json.loads(capsys.readouterr().out)["discarded"] == 6
    store = lm.load_store(lc.lesson_store_path())
    lm.validate_store(store)
    d1 = [r for r in store.records if r.id.endswith("learning-d1")]
    d2 = [r for r in store.records if r.id.endswith("learning-d2")]
    assert len(d1) == 6 and all(r.status == "discarded" for r in d1)
    assert all("discard:inbox-rejected:d1" in r.evidence_refs for r in d1)
    assert all(r.status == "active" for r in d2)
    assert {e["id"]: e["status"] for e in lc.read_inbox()}["d1"] == "rejected"
    assert lc.main(["--mark", "d1", "rejected"]) == 0  # idempotent
    assert json.loads(capsys.readouterr().out)["discarded"] == 0
    assert lc.main(["--promote-drafts"]) == 0  # rejected is not re-promoted
    assert json.loads(capsys.readouterr().out)["promoted"] == 0


def test_reject_unpromoted_entry_leaves_store_alone(capsys):
    _seed_entries(_draft("d1"))
    assert lc.main(["--mark", "d1", "rejected"]) == 0
    assert json.loads(capsys.readouterr().out)["discarded"] == 0
    assert not lc.lesson_store_path().exists()
    assert lc.read_inbox()[0]["status"] == "rejected"


def test_gate_secret_blocks_write_and_counts_attempts(capsys, monkeypatch):
    monkeypatch.setattr(lc, "redact", lambda text: text)  # gate is the 2nd line
    secret = "sk-" + "a1b2c3d4e5f6g7h8i9j0k1l2m3"  # secrets-gate: allow
    _seed_entries(_draft("d1"), _draft("d2", cita="nunca borres el vault entero"))
    # Bypass capture-time redaction: a secret that reached the inbox raw.
    entries = lc.read_inbox()
    entries[0]["regla"] = f"usar la clave {secret} siempre"
    _seed_entries(*entries)
    assert lc.main(["--promote-drafts"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["ids"] == ["d2"] and summary["skipped"] == 1
    by_id = {e["id"]: e for e in lc.read_inbox()}
    assert by_id["d1"]["stage"] == "draft"
    assert by_id["d1"]["promote_attempts"] == 1 and by_id["d1"]["promote_error"]
    assert secret not in lc.lesson_store_path().read_text(encoding="utf-8")
    for _ in range(4):
        lc.main(["--promote-drafts"])
    capsys.readouterr()
    assert {e["id"]: e for e in lc.read_inbox()}["d1"]["promote_attempts"] == 3


def test_gate_learned_rules_cap_rolls_back(monkeypatch, capsys):
    monkeypatch.setattr(lc, "LEARNED_RULES_MAX_BYTES", 400)
    _seed_entries(_draft("d1"))
    assert lc.main(["--promote-drafts"]) == 0
    capsys.readouterr()
    assert not lc.lesson_store_path().exists()
    entry = lc.read_inbox()[0]
    assert "learned-rules" in entry["promote_error"]
    assert entry["stage"] == "draft"


def test_unreadable_store_aborts_promote_and_reject(capsys):
    _seed_entries(_draft("d1"))
    lc.main(["--promote-drafts"])
    capsys.readouterr()
    path = lc.lesson_store_path()
    path.write_text("{not json", encoding="utf-8")
    _seed_entries(_draft("d2", cita="nunca borres el vault entero"))
    assert lc.main(["--promote-drafts"]) == 1
    assert "unreadable" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == "{not json"
    assert lc.read_inbox()[0]["stage"] == "draft"
    _seed_entries({**_draft("d1"), "stage": "rule_candidate", "promoted_at": "t"})
    assert lc.main(["--mark", "d1", "rejected"]) == 1
    assert "unreadable" in capsys.readouterr().err
    assert lc.read_inbox()[0]["status"] == "pending"
    assert path.read_text(encoding="utf-8") == "{not json"


def test_store_write_goes_through_vault_writer(monkeypatch):
    locks, writes = [], []
    real_lock, real_write = lc.writer_lock, lc.atomic_write_text

    def lock_spy(vault, *a, **k):
        locks.append(vault)
        return real_lock(vault, *a, **k)

    def write_spy(path, content):
        writes.append((path.name, bool(locks)))
        return real_write(path, content)

    monkeypatch.setattr(lc, "writer_lock", lock_spy)
    monkeypatch.setattr(lc, "atomic_write_text", write_spy)
    _seed_entries(_draft("d1"))
    lc.main(["--promote-drafts"])
    assert writes == [("store.json", True)]


def test_store_has_no_local_paths():
    _seed_entries(_draft("d1", evidence_ref="C:\\Users\\x\\t.jsonl:3"))
    lc.main(["--promote-drafts"])
    text = lc.lesson_store_path().read_text(encoding="utf-8")
    assert "Users" not in text and "t.jsonl" not in text and "inbox:d1" in text


def test_notice_dedupe_by_id_survives_same_second_and_bad_marker(capsys):
    payload = json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": "x",
            }
        }
    )
    _seed_entries(_draft("d1"), _draft("d2", cita="nunca borres el vault entero"))
    lc.main(["--promote-drafts"])  # both share one timestamp
    capsys.readouterr()
    ctx = json.loads(lc.augment_hook_output(payload))["hookSpecificOutput"]
    assert "2 auto-promovido(s)" in ctx["additionalContext"]
    assert "Learnings:" not in lc.augment_hook_output(payload)
    _seed_entries(
        *lc.read_inbox(),
        {
            **_draft("d3", cita="de ahora en adelante responde corto"),
            "stage": "rule_candidate",
            "promoted_at": "2026-12-13T00:00:00Z",
        },
    )
    out = json.loads(lc.augment_hook_output(payload))["hookSpecificOutput"]
    assert "1 auto-promovido(s)" in out["additionalContext"]
    lc._notice_path().write_text("garbage", encoding="utf-8")
    out = json.loads(lc.augment_hook_output(payload))["hookSpecificOutput"]
    assert "3 auto-promovido(s)" in out["additionalContext"]


def _promote_once(capsys):
    assert lc.main(["--promote-drafts"]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("bad", ["[]", '{"unexpected": 1}', "{not json", '"x"'])
def test_wrong_shape_store_aborts(bad, capsys):
    path = lc.lesson_store_path()
    path.parent.mkdir(parents=True)
    path.write_text(bad, encoding="utf-8")
    _seed_entries(_draft("d1"))
    assert lc.main(["--promote-drafts"]) == 1
    assert "unreadable" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == bad
    assert lc.read_inbox()[0]["stage"] == "draft"


def test_store_changed_between_read_and_write_aborts(monkeypatch, capsys):
    path = lc.lesson_store_path()
    path.parent.mkdir(parents=True)
    empty = json.dumps({"schema_version": "1", "records": []})
    path.write_text(empty, encoding="utf-8")
    real = lc._gate_failure

    def racing(old, new):
        path.write_text(empty + "\n ", encoding="utf-8")  # concurrent writer
        return real(old, new)

    monkeypatch.setattr(lc, "_gate_failure", racing)
    _seed_entries(_draft("d1"))
    assert lc.main(["--promote-drafts"]) == 1
    assert "changed since it was read" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == empty + "\n "
    assert lc.read_inbox()[0]["stage"] == "draft"


def test_ci_gate_failure_restores_previous_bytes(monkeypatch, capsys):
    path = lc.lesson_store_path()
    _seed_entries(_draft("d1"))
    _promote_once(capsys)
    before = path.read_bytes()
    _seed_entries(*lc.read_inbox(), _draft("d2", cita="nunca borres el vault entero"))
    monkeypatch.setattr(lc, "_run_ci_gate", lambda vault: "local_ci --fast exit 1")
    summary = _promote_once(capsys)
    assert summary["promoted"] == 0 and summary["ids"] == []
    assert path.read_bytes() == before
    by_id = {e["id"]: e for e in lc.read_inbox()}
    assert by_id["d2"]["stage"] == "draft"
    assert by_id["d2"]["promote_attempts"] == 1
    assert "local_ci" in by_id["d2"]["promote_error"]
    assert by_id["d1"]["stage"] == "rule_candidate"


def test_ci_gate_failure_removes_new_store(monkeypatch, capsys):
    monkeypatch.setattr(lc, "_run_ci_gate", lambda vault: "local_ci --fast exit 1")
    _seed_entries(_draft("d1"))
    _promote_once(capsys)
    assert not lc.lesson_store_path().exists()
    assert lc.read_inbox()[0]["stage"] == "draft"


@pytest.mark.parametrize(
    "result",
    [
        subprocess.CompletedProcess([], 1, "", ""),
        subprocess.TimeoutExpired("x", 1),
        FileNotFoundError("python"),
    ],
)
def test_run_ci_gate_fails_closed(monkeypatch, result):
    monkeypatch.undo()  # drop the autouse stub; keep real _run_ci_gate

    def fake_run(*_a, **_k):
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(lc.subprocess, "run", fake_run)
    assert lc._run_ci_gate(Path(".")) is not None
    monkeypatch.setattr(
        lc.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, "", "")
    )
    assert lc._run_ci_gate(Path(".")) is None


def test_ci_gate_command_is_fast_with_timeout(monkeypatch):
    monkeypatch.undo()
    calls = []

    def fake_run(command, **kw):
        calls.append({"command": command, **kw})
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(lc.subprocess, "run", fake_run)
    assert lc._run_ci_gate(Path("v")) is None
    assert len(calls) == 3
    assert calls[0]["command"][1:4] == ["-m", "src.local_ci", "--fast"]
    assert calls[1]["command"][1:] == [
        "-m",
        "src.vault_graph",
        "--vault",
        "v",
        "--no-telemetry",
    ]
    assert "--out" not in calls[1]["command"]
    assert calls[2]["command"][1:] == ["-m", "src.status", "--vault", "v"]
    assert all(c["timeout"] == lc.CI_GATE_TIMEOUT_SECONDS for c in calls)


@pytest.mark.parametrize(
    ("failing_module", "expected_label", "expected_calls"),
    [
        ("src.local_ci", "local_ci --fast", ["src.local_ci"]),
        ("src.vault_graph", "vault_graph", ["src.local_ci", "src.vault_graph"]),
        (
            "src.status",
            "status",
            ["src.local_ci", "src.vault_graph", "src.status"],
        ),
    ],
)
def test_ci_gate_order_and_failure_labels(
    monkeypatch, failing_module, expected_label, expected_calls
):
    monkeypatch.undo()
    calls = []

    def fake_run(command, **kw):
        calls.append(command)
        rc = 1 if command[2] == failing_module else 0
        return subprocess.CompletedProcess(command, rc, "", "")

    monkeypatch.setattr(lc.subprocess, "run", fake_run)
    reason = lc._run_ci_gate(Path("v"))
    assert [c[2] for c in calls] == expected_calls
    for cmd in calls:
        if cmd[2] == "src.vault_graph":
            assert "--out" not in cmd
            assert "--no-telemetry" in cmd
    assert reason == f"{expected_label} exit 1"


def test_ci_gate_argv_cwd_are_valid_for_local_ci_cli(monkeypatch, tmp_path):
    monkeypatch.undo()
    real_run = subprocess.run
    calls = []

    def fake_run(command, **kw):
        calls.append({"command": command, **kw})
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(lc.subprocess, "run", fake_run)
    assert lc._run_ci_gate(tmp_path) is None
    repo = Path(lc.__file__).resolve().parent.parent
    assert len(calls) == 3
    for call in calls:
        assert Path(call["cwd"]) == repo
    local_ci_call, graph_call, status_call = calls
    assert local_ci_call["command"][1:3] == ["-m", "src.local_ci"]
    helped = real_run(
        [sys.executable, "-m", "src.local_ci", "--help"],
        cwd=local_ci_call["cwd"],
        capture_output=True,
        text=True,
    )
    assert helped.returncode == 0 and "--vault" in helped.stdout
    assert local_ci_call["command"][-2:] == ["--vault", str(tmp_path)]
    assert graph_call["command"][1:5] == [
        "-m",
        "src.vault_graph",
        "--vault",
        str(tmp_path),
    ]
    assert status_call["command"][1:5] == ["-m", "src.status", "--vault", str(tmp_path)]


def test_promote_gate_gets_real_vault_not_store_override_dir(
    monkeypatch, tmp_path, capsys
):
    real_vault = tmp_path / "vault"
    real_vault.mkdir()
    store = tmp_path / "elsewhere" / "store.json"
    monkeypatch.setenv("FBK_LESSON_STORE", str(store))
    monkeypatch.setattr(lc, "resolve_vault", lambda *a, **k: real_vault)
    got = []
    monkeypatch.setattr(lc, "_run_ci_gate", lambda vault: got.append(vault))
    _seed_entries(_draft("d1"))
    _promote_once(capsys)
    assert got == [real_vault]


def test_ci_gate_failure_summary_names_failed_checks_without_paths(monkeypatch):
    monkeypatch.undo()
    out = (
        "lesson-memory    NO_COVERAGE\n"
        "  store not found: C:\\Users\\me\\x\\lesson-memory.json\n"
        "measurable-gate  FAIL\n"
        "  fix: python -m src.measurable_gate --vault C:\\Users\\me\\v\n"
        "pytest           FAIL\n"
        "black            PASS\n"
    )
    monkeypatch.setattr(
        lc.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess([], 1, out, ""),
    )
    reason = lc._run_ci_gate(Path("v"))
    assert reason == "local_ci --fast exit 1: FAIL: measurable-gate, pytest"
    assert "Users" not in reason and len(reason) < 300


def test_cli_rejects_no_ci_gate_flag():
    with pytest.raises(SystemExit) as exc:
        lc.main(["--promote-drafts", "--no-ci-gate"])
    assert exc.value.code == 2


def test_promote_drafts_ci_gate_false_skips_gate(monkeypatch):
    def boom(vault):
        raise AssertionError("gate must not run")

    monkeypatch.setattr(lc, "_run_ci_gate", boom)
    _seed_entries(_draft("d1"))
    summary = lc.promote_drafts(ci_gate=False)
    assert summary is not None and summary["promoted"] == 1


@pytest.mark.parametrize(
    ("failing_module", "expected_label"),
    [
        ("src.vault_graph", "vault_graph"),
        ("src.status", "status"),
    ],
)
def test_ci_gate_failure_in_vault_graph_or_status_restores_store(
    monkeypatch, tmp_path, capsys, failing_module, expected_label
):
    path = lc.lesson_store_path()
    _seed_entries(_draft("d1"))
    _promote_once(capsys)
    before = path.read_bytes()
    _seed_entries(*lc.read_inbox(), _draft("d2", cita="nunca borres el vault entero"))

    state = lc.state_dir()
    monkeypatch.undo()
    monkeypatch.setenv("FBK_STATE_DIR", str(state))
    monkeypatch.setenv("FBK_LESSON_STORE", str(path))
    fake_vault = tmp_path / "vault"
    fake_vault.mkdir()
    monkeypatch.setattr(lc, "resolve_vault", lambda *a, **k: fake_vault)

    seen_modules = []

    def fake_run(command, **kw):
        mod = command[2]
        seen_modules.append(mod)
        rc = 1 if mod == failing_module else 0
        return subprocess.CompletedProcess(command, rc, "", "")

    monkeypatch.setattr(lc.subprocess, "run", fake_run)
    summary = _promote_once(capsys)
    assert failing_module in seen_modules
    assert summary["promoted"] == 0 and summary["ids"] == []
    assert path.read_bytes() == before
    by_id = {e["id"]: e for e in lc.read_inbox()}
    assert by_id["d2"]["stage"] == "draft"
    assert by_id["d2"]["promote_attempts"] == 1
    assert expected_label in by_id["d2"]["promote_error"]
    assert by_id["d1"]["stage"] == "rule_candidate"


def test_unreadable_notice_marker_is_rewritten_after_one_repeat():
    payload = json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": "x",
            }
        }
    )
    _seed_entries({**_draft("d1"), "stage": "rule_candidate", "promoted_at": "t"})
    lc._notice_path().parent.mkdir(parents=True, exist_ok=True)
    lc._notice_path().write_text("garbage", encoding="utf-8")
    assert "1 auto-promovido(s)" in lc.augment_hook_output(payload)
    assert json.loads(lc._notice_path().read_text(encoding="utf-8")) == {
        "notified": ["d1"]
    }
    assert "Learnings:" not in lc.augment_hook_output(payload)
