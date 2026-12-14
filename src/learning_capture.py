"""Automatic capture of learnings from Claude Code transcripts.

Governance: capture and proposal are automatic, promotion is not. This module
stores ``stage: observation`` candidates in an inbox that lives OUTSIDE
the vault (``$FBK_STATE_DIR/learning-inbox.jsonl``). It never writes Claude
memory, ``learned-rules.md`` or any rule. ``--mark`` changes the ``status``
field of an inbox line and nothing else. The one exception is
``--promote-drafts`` (operator directive 2026-12-13): drafts repeated in two
sessions become ``lesson-memory.json`` records advanced via ``auto_promote`` up
to ``rule_candidate`` and never to ``core_rule``, which needs the operator.

Pipeline:

1. Deterministic: scan the transcript for user turns that are corrections or
   standing preferences (informal Spanish patterns) and pair each with a short
   summary of the previous assistant text.
2. Optional local model (Ollama, structured outputs) turns the fragments into
   general rules. Any failure degrades to fragments with ``regla: null``.
3. Drop candidates already known in memory or learned-rules; count repeats in
   the inbox and mark observations seen in two sessions as drafts.
4. Redact secrets, then append new candidates to the inbox. Re-running is idempotent.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src import secrets_gate
from src.lesson_memory import (
    STAGES,
    Record,
    Store,
    PromotionError,
    auto_promote,
    discard,
    dump_store,
    load_store,
    render_learned_rules,
    validate_store,
)
from src._vault import LockTimeout, atomic_write_text, resolve_note
from src.vault_lock import writer_lock
from src.vault_resolve import VaultProblem, resolve_vault

DEFAULT_MODEL = "qwen3:4b"
OLLAMA_URL = "http://localhost:11434"
INBOX_NAME = "learning-inbox.jsonl"
NOTICE_NAME = "learning-notice.json"
PROMOTE_STAGE = "rule_candidate"
LEARNED_RULES_MAX_BYTES = 4096
MAX_PROMOTE_ATTEMPTS = 3
CI_GATE_TIMEOUT_SECONDS = 900
TIPOS = ("feedback", "preferencia", "proyecto")
STATUSES = ("pending", "accepted", "rejected")

USER_TEXT_MAX = 600
ASSISTANT_SUMMARY_MAX = 400
#: ~6000 tokens at ~3 chars/token for informal Spanish.
PROMPT_CHARS_MAX = 18000
SIMILARITY_THRESHOLD = 0.8
MIN_SIMILARITY_TOKENS = 4
MIN_REPEAT_QUOTE_CHARS = 20
LOCK_TIMEOUT_SECONDS = 5.0
LOCK_RETRY_SECONDS = 0.05
LOCK_STALE_SECONDS = 60.0
BUSY_MESSAGE = "learning_capture: inbox ocupado (lock), no se escribió nada"
REDACTED = "[REDACTED]"
#: Shapes ``secrets_gate`` does not cover but that must never reach the inbox.
_EXTRA_SECRET_PATTERNS = (
    re.compile(
        r"(?<![A-Za-z0-9_])eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"
    ),
)
#: A clause of a memory line needs this many tokens to count for dedupe.
MIN_CLAUSE_TOKENS = 4
_CLAUSE_SPLIT = re.compile(r"[;.:—–]|\s-\s")
_MD_LINK_TARGET = re.compile(r"\]\([^)]*\)")

_PATTERN_SOURCES = (
    r"de nuevo",
    r"otra vez",
    r"ya te dije",
    r"no habiamos quedado",
    r"no quiero (?:tener que )?repetir",
    r"\bsiempre\b",
    r"\bnunca\b",
    r"\bno (?:lo )?hagas\b",
    r"te lo he pedido",
    r"por que no\b",
    r"mierda",
    r"imbecil",
    r"carajo",
    r"\bquiero que\b",
    r"de ahora en adelante",
    r"para futuras ocasiones",
)
_PATTERNS = tuple(re.compile(src) for src in _PATTERN_SOURCES)

_STRIP_BLOCKS = re.compile(
    r"<(system-reminder|pasted_content|task-notification)\b[^>]*>.*?</\1>",
    re.DOTALL,
)
#: Whole-message markers: harness chatter, never an operator utterance.
_IGNORED_PREFIXES = (
    "<system-reminder",
    "<task-notification",
    "<pasted_content",
    "<command-",
    "<local-command",
    "caveat:",
    "[request interrupted",
    "this session is being continued",  # harness compaction summary
)
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)
_TOKEN = re.compile(r"[a-z0-9ñ]{3,}")

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "candidatos": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "regla": {"type": "string"},
                    "porque": {"type": "string"},
                    "cita": {"type": "string"},
                    "tipo": {"type": "string", "enum": list(TIPOS)},
                },
                "required": ["regla", "porque", "cita", "tipo"],
            },
        }
    },
    "required": ["candidatos"],
}

SYSTEM_PROMPT = (
    "Eres un extractor de reglas de trabajo. Recibes fragmentos numerados con "
    "turnos del usuario (correcciones o preferencias) y el contexto del "
    "asistente. Propone reglas generales y accionables, en español, SOLO si la "
    "cita del usuario las respalda literalmente. No inventes. 'cita' debe ser "
    "una copia exacta de un fragmento del usuario, SIN la etiqueta del turno "
    "(no incluyas '[n] USUARIO:'). 'tipo' es feedback, "
    "preferencia o proyecto. Si nada es generalizable devuelve candidatos: []."
)


#: Turn label the prompt puts before each user fragment; the quote check
#: strips it (see ``_LABEL_RE``) because small models copy it into ``cita``.
_LABEL_FORMAT = "[{number}] USUARIO:"
_label_head, _label_tail = _LABEL_FORMAT.split("{number}")
_LABEL_RE = re.compile(
    rf"^\s*{re.escape(_label_head)}\d+{re.escape(_label_tail)}\s*", re.IGNORECASE
)
_QUOTE_TABLE = str.maketrans(
    {"\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2018": "'", "\u2019": "'"}
)
_EDGE_QUOTES = " \t\r\n\"'`"


# --- paths ------------------------------------------------------------------


def state_dir() -> Path:
    override = os.environ.get("FBK_STATE_DIR")
    if override:
        return Path(override)
    return Path.home() / ".local" / "state" / "frankenbrain"


def inbox_path() -> Path:
    return state_dir() / INBOX_NAME


def lesson_store_path() -> Path:
    override = os.environ.get("FBK_LESSON_STORE")
    if override:
        return Path(override)
    return resolve_vault() / "10_Specs" / "arquitectura" / "lesson-memory.json"


# --- text helpers -----------------------------------------------------------


def _fold(text: str) -> str:
    """Lowercase and strip accents so patterns match informal typing."""
    decomposed = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


def _tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(_fold(text)))


def _similar(a: str, b: str) -> bool:
    """Overlap coefficient on token sets; short texts never match."""
    ta, tb = _tokens(a), _tokens(b)
    if min(len(ta), len(tb)) < MIN_SIMILARITY_TOKENS:
        return False
    return len(ta & tb) / min(len(ta), len(tb)) >= SIMILARITY_THRESHOLD


def redact(text: str) -> str:
    """Replace anything ``secrets_gate`` would flag with ``[REDACTED]``."""
    for _kind, pattern in secrets_gate._PATTERNS:

        def _sub(match: re.Match[str]) -> str:
            if match.groups():
                return match.group(0).replace(match.group(1), REDACTED)
            return REDACTED

        text = pattern.sub(_sub, text)
    for pattern in _EXTRA_SECRET_PATTERNS:
        text = pattern.sub(REDACTED, text)
    if secrets_gate.scan_text(text, "inbox"):
        return REDACTED
    return text


# --- transcript -------------------------------------------------------------


def _message_text(message: dict[str, Any]) -> str | None:
    """Plain text of a message, or ``None`` if it carries tool results only."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    parts = [
        block.get("text", "")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    return "\n".join(parts) if parts else None


def _clean_user_text(raw: str) -> str | None:
    stripped = raw.strip()
    if stripped.lower().startswith(_IGNORED_PREFIXES):
        return None
    cleaned = _STRIP_BLOCKS.sub("", stripped).strip()
    return cleaned or None


def extract_fragments(transcript: Path) -> list[dict[str, Any]]:
    """Deterministic pass: correction/preference turns with assistant context."""
    fragments: list[dict[str, Any]] = []
    seen: set[str] = set()
    last_assistant = ""
    with transcript.open(encoding="utf-8", errors="replace") as handle:
        for index, line in enumerate(handle, start=1):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict) or entry.get("isSidechain"):
                continue
            message = entry.get("message")
            if not isinstance(message, dict):
                continue
            kind = entry.get("type") or message.get("role")
            text = _message_text(message)
            if text is None:
                continue
            if kind == "assistant":
                if text.strip():
                    last_assistant = text.strip()
                continue
            if kind != "user" or entry.get("isMeta"):
                continue
            user = _clean_user_text(text)
            if user is None:
                continue
            folded = _fold(user)
            if not any(p.search(folded) for p in _PATTERNS):
                continue
            user = user[:USER_TEXT_MAX]
            key = " ".join(_TOKEN.findall(folded))
            if key in seen:
                continue
            seen.add(key)
            fragments.append(
                {
                    "texto": user,
                    "asistente": last_assistant[:ASSISTANT_SUMMARY_MAX],
                    "line": index,
                }
            )
    return fragments


# --- local model ------------------------------------------------------------


def _build_prompt(fragments: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    used = 0
    for number, frag in enumerate(fragments, start=1):
        block = (
            f"{_LABEL_FORMAT.format(number=number)} {frag['texto']}\n"
            f"    ASISTENTE (antes): {frag['asistente']}"
        )
        if used + len(block) > PROMPT_CHARS_MAX:
            break
        blocks.append(block)
        used += len(block)
    return "\n\n".join(blocks)


def _post_chat(payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def call_ollama(model: str, prompt: str, timeout: float = 600.0) -> str:
    # Runs detached at SessionEnd/PreCompact, so a long timeout costs nothing;
    # qwen3:4b (55 % GPU on 4 GB VRAM) took ~84 s for 9 fragments in the A/B.
    """Structured-output chat call; returns the raw message content."""
    payload: dict[str, Any] = {
        "model": model,
        "stream": False,
        "think": False,
        "format": SCHEMA,
        "options": {"num_ctx": 8192, "temperature": 0},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
    }
    try:
        body = _post_chat(payload, timeout)
    except urllib.error.HTTPError as exc:
        if exc.code != 400:
            raise
        # Model without thinking support rejects the flag; retry without it.
        payload.pop("think")
        body = _post_chat(payload, timeout)
    return str(body["message"]["content"])


def parse_candidates(raw: str) -> list[dict[str, str]] | None:
    """Validate model output against the schema; ``None`` when unusable."""
    try:
        data = json.loads(_THINK_BLOCK.sub("", raw).strip())
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("candidatos"), list):
        return None
    valid: list[dict[str, str]] = []
    for item in data["candidatos"]:
        if not isinstance(item, dict):
            continue
        fields = {k: item.get(k) for k in ("regla", "porque", "cita", "tipo")}
        if not all(isinstance(v, str) and v.strip() for v in fields.values()):
            continue
        if fields["tipo"] not in TIPOS:
            continue
        valid.append({k: str(v).strip() for k, v in fields.items()})
    return valid


def _squash(text: str) -> str:
    return " ".join(_fold(text).split())


def strip_turn_label(quote: str) -> str:
    """Drop a leading turn label and wrapping quotes from a model citation."""
    text = quote.translate(_QUOTE_TABLE).strip(_EDGE_QUOTES)
    text = _LABEL_RE.sub("", text, count=1)
    return text.strip(_EDGE_QUOTES)


def _match_form(text: str) -> str:
    return _squash(text.translate(_QUOTE_TABLE))


def propose(fragments: list[dict[str, Any]], model: str) -> list[dict[str, Any]] | None:
    """Model pass. ``None`` means the model was unusable (caller falls back)."""
    if not fragments:
        return []
    try:
        raw = call_ollama(model, _build_prompt(fragments))
    except (OSError, urllib.error.URLError, KeyError, ValueError):
        return None
    parsed = parse_candidates(raw)
    if parsed is None:
        return None
    results: list[dict[str, Any]] = []
    for cand in parsed:
        cita = strip_turn_label(cand["cita"])
        quote = _match_form(cita)
        if not quote:
            continue
        source = next((f for f in fragments if quote in _match_form(f["texto"])), None)
        if source is None:  # citation not literal: do not trust the rule
            continue
        results.append({**cand, "cita": cita, "line": source["line"]})
    return results


# --- known knowledge --------------------------------------------------------


def known_texts() -> list[str]:
    """Lines of Claude memory notes and learned-rules, for dedupe."""
    paths = list(Path.home().glob(".claude/projects/*/memory/*.md"))
    root = Path(__file__).resolve().parent.parent
    paths.append(root / "vault" / "00_System" / "learned-rules.md")
    lines: list[str] = []
    for path in paths:
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw in content.splitlines():
            line = raw.strip()
            if not line:
                continue
            lines.append(line)
            # A one-line memory index packs several rules; compare each clause
            # too, so a short rule is not diluted by its neighbours.
            clauses = _CLAUSE_SPLIT.split(_MD_LINK_TARGET.sub("]", line))
            lines.extend(
                c.strip()
                for c in clauses
                if len(_tokens(c)) >= MIN_CLAUSE_TOKENS and c.strip() != line
            )
    return lines


# --- inbox ------------------------------------------------------------------


def read_inbox(path: Path | None = None) -> list[dict[str, Any]]:
    target = path or inbox_path()
    if not target.exists():
        return []
    entries: list[dict[str, Any]] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def _quote_key(text: str) -> str:
    """Normalised quote: no turn label, quotes, accents, case or spacing."""
    return " ".join(_TOKEN.findall(_fold(strip_turn_label(text))))


def same_quote(a: str, b: str) -> bool:
    """True when two quotes are the same utterance or one holds the other."""
    ka, kb = _quote_key(a), _quote_key(b)
    if min(len(ka.split()), len(kb.split())) < MIN_SIMILARITY_TOKENS:
        return ka == kb and bool(ka)
    return ka in kb or kb in ka or _similar(ka, kb)


def _entry_id(session_id: str, line: int, cita: str) -> str:
    digest = hashlib.sha1(f"{session_id}|{line}|{_squash(cita)}".encode("utf-8"))
    return digest.hexdigest()[:12]


def _repeat_entry(entry: dict[str, Any], session_id: str) -> dict[str, Any]:
    sessions = entry.get("seen_sessions")
    if not isinstance(sessions, list):
        sessions = [entry["session_id"]] if entry.get("session_id") else []
    seen_sessions = list(dict.fromkeys([*sessions, session_id]))
    repeats = entry.get("repeats", 0)
    updated = {**entry, "seen_sessions": seen_sessions}
    if session_id not in sessions:
        updated = {
            **updated,
            "repeats": (repeats if isinstance(repeats, int) else 0) + 1,
        }
    if len(seen_sessions) >= 2 and entry.get("stage") in (None, "observation"):
        updated = {**updated, "stage": "draft"}
    return updated


def _can_count_repeat(entry: dict[str, Any], cita: str) -> bool:
    return (
        entry.get("status") != "rejected"
        and len(cita) >= MIN_REPEAT_QUOTE_CHARS
        and len(str(entry.get("cita") or "")) >= MIN_REPEAT_QUOTE_CHARS
    )


@contextmanager
def _inbox_lock(target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = target.with_name(target.name + ".lock")
    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
    while True:
        try:
            descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                stale = time.time() - lock.stat().st_mtime > LOCK_STALE_SECONDS
            except FileNotFoundError:
                continue
            except OSError:
                stale = False
            if stale:
                try:
                    lock.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    yield False
                    return
                continue
            if time.monotonic() >= deadline:
                yield False
                return
            time.sleep(LOCK_RETRY_SECONDS)
        except OSError:
            yield False
            return
    try:
        os.close(descriptor)
        yield True
    finally:
        lock.unlink(missing_ok=True)


def _rewrite_inbox(updates: dict[str, dict[str, Any]]) -> None:
    target = inbox_path()
    lines = target.read_bytes().splitlines(keepends=True)
    rewritten: list[bytes] = []
    for line in lines:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            entry = None
        replacement = updates.get(entry.get("id")) if isinstance(entry, dict) else None
        if replacement is None:
            rewritten.append(line)
            continue
        ending = (
            b"\r\n"
            if line.endswith(b"\r\n")
            else b"\n" if line.endswith(b"\n") else b""
        )
        rewritten.append(
            json.dumps(replacement, ensure_ascii=False).encode("utf-8") + ending
        )
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(b"".join(rewritten))
            handle.flush()
            os.fsync(handle.fileno())
        if target.exists():
            shutil.copymode(target, temporary)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def capture(
    transcript: Path, session_id: str, model: str, use_model: bool = True
) -> dict[str, int]:
    """Run the full pipeline; returns counts. Writes only to the inbox."""
    fragments = extract_fragments(transcript)
    proposed = propose(fragments, model) if use_model else None
    model_used = model if proposed is not None else None
    if proposed is None:
        proposed = [
            {"regla": None, "porque": None, "cita": f["texto"], "tipo": None, **f}
            for f in fragments
        ]
    with _inbox_lock(inbox_path()) as acquired:
        if not acquired:
            print(BUSY_MESSAGE, file=sys.stderr)
            return {
                "fragments": len(fragments),
                "written": 0,
                "skipped": 0,
                "skipped_decided": 0,
                "locked": 1,
            }
        return _capture_proposed(
            transcript, session_id, proposed, model_used, fragments
        )


def _capture_proposed(
    transcript: Path,
    session_id: str,
    proposed: list[dict[str, Any]],
    model_used: str | None,
    fragments: list[dict[str, Any]],
) -> dict[str, int]:
    existing = read_inbox()
    known = known_texts()
    seen_ids = {e.get("id") for e in existing}
    prior = [str(e.get("regla") or e.get("cita") or "") for e in existing]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_lines: list[dict[str, Any]] = []
    updates: dict[str, dict[str, Any]] = {}
    skipped = 0
    skipped_decided = 0
    for cand in proposed:
        cita = redact(str(cand["cita"]))
        regla = redact(cand["regla"]) if cand.get("regla") else None
        entry_id = _entry_id(session_id, cand["line"], cand["cita"])
        probe = regla or cita
        if entry_id in seen_ids:
            skipped += 1
            continue
        decided_match = next(
            (
                e
                for e in existing
                if e.get("status") in STATUSES
                and isinstance(e.get("cita"), str)
                and same_quote(cita, e["cita"])
            ),
            None,
        )
        if decided_match is not None:
            if decided_match.get("id") and _can_count_repeat(decided_match, cita):
                entry = updates.get(decided_match.get("id"), decided_match)
                updates[entry["id"]] = _repeat_entry(entry, session_id)
            skipped_decided += 1
            continue
        prior_match = next(
            (
                e
                for e in existing
                if any(
                    _similar(text, str(e.get("regla") or e.get("cita") or ""))
                    for text in {probe, cita}
                )
            ),
            None,
        )
        if prior_match is not None:
            if prior_match.get("id") and _can_count_repeat(prior_match, cita):
                entry = updates.get(prior_match.get("id"), prior_match)
                updates[entry["id"]] = _repeat_entry(entry, session_id)
            skipped += 1
            continue
        if any(
            _similar(text, other) for text in {probe, cita} for other in known + prior
        ):
            skipped += 1
            continue
        prior.append(probe)
        seen_ids.add(entry_id)
        new_lines.append(
            {
                "id": entry_id,
                "session_id": session_id,
                "created_at": now,
                "stage": "observation",
                "status": "pending",
                "model": model_used,
                "regla": regla,
                "porque": redact(cand["porque"]) if cand.get("porque") else None,
                "cita": cita,
                "tipo": cand.get("tipo"),
                "evidence_ref": f"{transcript}:{cand['line']}",
            }
        )
    if updates:
        _rewrite_inbox(updates)
    if new_lines:
        target = inbox_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            for entry in new_lines:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return {
        "fragments": len(fragments),
        "written": len(new_lines),
        "skipped": skipped,
        "skipped_decided": skipped_decided,
    }


def mark(entry_id: str, status: str) -> bool:
    """Change ``status`` of one inbox line. Never touches memory or rules."""
    return _mark(entry_id, status) == "ok"


def _mark(entry_id: str, status: str) -> str:
    """Return "ok", "missing" (id not found) or "locked" (inbox lock busy)."""
    return _mark_detail(entry_id, status)[0]


class StoreUnreadable(ValueError):
    """The lesson store exists but cannot be parsed or validated."""


class StoreChanged(ValueError):
    """The store file changed between read and write; nothing was written."""


def _read_bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def _load_store_strict(path: Path) -> tuple[Store, bytes | None]:
    """Load the store plus its exact bytes; any unreadable shape aborts.

    A missing file is an empty store. An existing file must be a JSON object
    that ``lesson_memory`` parses and validates: ``[]`` or an unparsable file
    is never treated as empty, because a write would replace real records.
    """
    raw = _read_bytes(path)
    if raw is None:
        return load_store(path), None
    try:
        if not isinstance(json.loads(raw.decode("utf-8")), dict):
            raise ValueError("top-level JSON value must be an object")
        store = load_store(path)
        validate_store(store)
    except (OSError, ValueError) as exc:
        raise StoreUnreadable(
            f"lesson store exists but is unreadable ({path.name}): {exc}; "
            "nothing written"
        ) from exc
    return store, raw


def _discard_promoted(entry: dict[str, Any]) -> int:
    """Discard the lesson records created for a promoted entry; return count."""
    path = lesson_store_path()
    with _store_lock(path):
        store, raw = _load_store_strict(path)
        obs_id = f"learning-{entry['id']}"
        chain_ids = {obs_id} | {
            f"{stage}-{obs_id}" for stage in STAGES[1 : STAGES.index(PROMOTE_STAGE) + 1]
        }
        discarded = 0
        for record in store.records:
            if record.id in chain_ids and record.status == "active":
                store = discard(
                    store, record.id, reason=f"inbox-rejected:{entry['id']}"
                )
                discarded += 1
        if discarded:
            _write_store(path, store, expect=raw)
        return discarded


def _mark_detail(entry_id: str, status: str) -> tuple[str, int]:
    """Like ``_mark`` plus the number of lesson records discarded.

    Rejecting a promoted entry discards its lesson records first (audit trail
    kept by ``lesson_memory.discard``), then rewrites the inbox.
    """
    target = inbox_path()
    with _inbox_lock(target) as acquired:
        if not acquired:
            return "locked", 0
        entries = read_inbox(target)
        matches = [entry for entry in entries if entry.get("id") == entry_id]
        if not matches:
            return "missing", 0
        discarded = 0
        if status == "rejected":
            for entry in matches:
                if entry.get("promoted_at") or entry.get("stage") == PROMOTE_STAGE:
                    discarded += _discard_promoted(entry)
        _rewrite_inbox({e["id"]: {**e, "status": status} for e in matches})
        return "ok", discarded


def pending() -> list[dict[str, Any]]:
    return [e for e in read_inbox() if e.get("status") == "pending"]


def drafts() -> list[dict[str, Any]]:
    return [e for e in read_inbox() if e.get("stage") == "draft"]


def _store_location(path: Path) -> tuple[Path, str]:
    """(vault, relative path) for ``write_note_file``; an override lives alone."""
    try:
        vault = resolve_vault()
        return vault, path.resolve().relative_to(vault.resolve()).as_posix()
    except (VaultProblem, ValueError):
        path.parent.mkdir(parents=True, exist_ok=True)
        return path.parent, path.name


@contextmanager
def _store_lock(path: Path):
    """Hold the vault writer lock across read, modify and write of the store."""
    vault, _ = _store_location(path)
    with writer_lock(vault):
        yield


def _write_store(path: Path, store: Store, expect: bytes | None) -> bytes:
    """Atomic write; caller holds ``_store_lock``. Aborts if the file changed."""
    validate_store(store)
    vault, relative = _store_location(path)
    target = resolve_note(vault, relative)
    if _read_bytes(target) != expect:
        raise StoreChanged("lesson store changed since it was read; nothing written")
    content = json.dumps(dump_store(store), ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(target, content)
    return content.encode("utf-8")


def _restore_store(path: Path, written: bytes, previous: bytes | None) -> bool:
    """Undo our write; refuse when somebody else changed the file since."""
    with _store_lock(path):
        if _read_bytes(path) != written:
            return False
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            atomic_write_text(path, previous.decode("utf-8"))
        return True


_GATE_FAIL_LINE = re.compile(r"^(\S+)\s+FAIL\b")
_LOCAL_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|/)[^\s'\"]+")
GATE_SUMMARY_MAX_CHARS = 300


def _gate_summary(output: str) -> str:
    """Names of the failed local_ci checks, redacted, no local paths, short."""
    failed = [
        m.group(1) for line in output.splitlines() if (m := _GATE_FAIL_LINE.match(line))
    ]
    if not failed:
        return ""
    text = _LOCAL_PATH.sub("<path>", redact("FAIL: " + ", ".join(failed)))
    return text[:GATE_SUMMARY_MAX_CHARS]


def _run_ci_gate(vault: Path) -> str | None:
    """Run ``python -m src.local_ci --fast``; ``None`` = pass, else the reason.

    *vault* must be the real vault (local_ci reads its specs from it), never the
    directory of an overridden lesson store.
    """
    command = [sys.executable, "-m", "src.local_ci", "--fast", "--vault", str(vault)]
    try:
        done = subprocess.run(
            command,
            cwd=Path(__file__).resolve().parent.parent,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=CI_GATE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"local_ci could not run: {type(exc).__name__}"
    if done.returncode != 0:
        summary = _gate_summary(done.stdout or "")
        reason = f"local_ci --fast exit {done.returncode}"
        return f"{reason}: {summary}" if summary else reason
    return None


def _has_secret(text: str) -> bool:
    return bool(
        secrets_gate.scan_text(text, "lesson")
        or any(p.search(text) for p in _EXTRA_SECRET_PATTERNS)
    )


def _gate_failure(old: Store, new: Store) -> str | None:
    """Cheap deterministic gates; ``None`` means the new store may be written."""
    try:
        validate_store(new)
    except ValueError as exc:
        return f"validate: {exc}"
    known = {r.id for r in old.records}
    for record in new.records:
        if record.id not in known and _has_secret(
            json.dumps(dump_store(Store("1", (record,)))["records"][0])
        ):
            return f"secret pattern in {record.id}"
    before = render_learned_rules(old, max_bytes=LEARNED_RULES_MAX_BYTES)
    after = render_learned_rules(new, max_bytes=LEARNED_RULES_MAX_BYTES)
    if "_Truncated:" in after and "_Truncated:" not in before:
        return f"learned-rules exceeds {LEARNED_RULES_MAX_BYTES} bytes"
    return None


def _advance_to_candidate(store: Store, entry: dict[str, Any], now: str) -> Store:
    """Create (if absent) the observation for *entry* and auto-promote it."""
    obs_id = f"learning-{entry['id']}"
    text = redact(str(entry.get("regla") or entry.get("cita") or ""))
    refs = (f"inbox:{entry['id']}",)
    if obs_id not in {r.id for r in store.records}:
        store = Store(
            schema_version=store.schema_version,
            records=store.records
            + (
                Record(
                    id=obs_id,
                    stage="observation",
                    status="active",
                    parent_id=None,
                    source="learning_capture",
                    timestamp=now,
                    task_type=str(entry.get("tipo") or ""),
                    actor="operator",
                    capability="",
                    evidence_refs=refs,
                    body=text,
                ),
            ),
        )
    ids = {r.id for r in store.records}
    parent = obs_id
    for stage in STAGES[1 : STAGES.index(PROMOTE_STAGE) + 1]:
        new_id = f"{stage}-{obs_id}"
        if new_id not in ids:
            store = auto_promote(
                store, parent, new_id=new_id, timestamp=now, evidence_refs=refs
            )
            ids.add(new_id)
        parent = new_id
    return store


def promote_drafts(ci_gate: bool = True) -> dict[str, Any] | None:
    """Promote inbox drafts to ``rule_candidate``; ``None`` when the lock is busy.

    Safe-zone gates (decision-log 2026-11-29): in-process deterministic gates
    per entry (lesson_memory validation, secret scan of every new record,
    learned-rules size cap), then the store is written under the vault writer
    lock and ``python -m src.local_ci --fast`` runs as the full gate. If that
    fails, times out or cannot run, the store's previous bytes are restored
    (or the file removed) and the entries stay drafts. Failures record
    ``promote_error`` and ``promote_attempts``; after ``MAX_PROMOTE_ATTEMPTS``
    an entry is no longer retried. An unreadable store aborts the whole run.
    ``ci_gate=False`` (``--no-ci-gate``) exists for tests only.
    """
    target = inbox_path()
    store_path = lesson_store_path()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # outcome per entry id: error string, or None when promoted
    outcome: dict[str, str | None] = {}
    skipped = 0
    previous = written = None
    with _inbox_lock(target) as acquired:
        if not acquired:
            return None
        with _store_lock(store_path):
            store, previous = _load_store_strict(store_path)
            for entry in read_inbox(target):
                if entry.get("stage") != "draft":
                    continue
                text = str(entry.get("regla") or entry.get("cita") or "").strip()
                attempts = entry.get("promote_attempts")
                attempts = attempts if isinstance(attempts, int) else 0
                if (
                    entry.get("status") == "rejected"
                    or entry.get("promoted_at")
                    or not entry.get("id")
                    or not text
                    or attempts >= MAX_PROMOTE_ATTEMPTS
                ):
                    skipped += 1
                    continue
                try:
                    candidate = _advance_to_candidate(store, entry, now)
                    failure = _gate_failure(store, candidate)
                except (PromotionError, ValueError) as exc:
                    candidate, failure = store, f"promote: {exc}"
                outcome[entry["id"]] = failure
                if failure is None:
                    store = candidate
            if any(v is None for v in outcome.values()):
                written = _write_store(store_path, store, expect=previous)
    if written is not None and ci_gate:
        try:
            reason = _run_ci_gate(resolve_vault())
        except VaultProblem:
            reason = "local_ci could not run: vault unresolved"
        if reason is not None:
            restored = _restore_store(store_path, written, previous)
            suffix = "" if restored else " (store changed meanwhile: not restored)"
            outcome = {
                k: (v if v is not None else reason + suffix) for k, v in outcome.items()
            }
    with _inbox_lock(target) as acquired:
        if not acquired:
            return None
        promoted: list[str] = []
        updates: dict[str, dict[str, Any]] = {}
        for entry in read_inbox(target):
            if entry.get("id") not in outcome:
                continue
            failure = outcome[entry["id"]]
            if failure is None:
                promoted.append(entry["id"])
                updates[entry["id"]] = {
                    **{k: v for k, v in entry.items() if k != "promote_error"},
                    "stage": PROMOTE_STAGE,
                    "promoted_at": now,
                }
                continue
            attempts = entry.get("promote_attempts")
            updates[entry["id"]] = {
                **entry,
                "promote_error": failure,
                "promote_attempts": (attempts if isinstance(attempts, int) else 0) + 1,
            }
            skipped += 1
        if updates:
            _rewrite_inbox(updates)
    return {"promoted": len(promoted), "skipped": skipped, "ids": promoted}


def _notice_path() -> Path:
    return state_dir() / NOTICE_NAME


def _notified_ids() -> tuple[set[str], bool]:
    """(ids, marker_unreadable); a missing marker is fine, a broken one is not."""
    try:
        raw = _notice_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return set(), False
    except OSError:
        return set(), True
    try:
        return {str(i) for i in json.loads(raw)["notified"]}, False
    except (ValueError, KeyError, TypeError):
        return set(), True


def _learnings_notice() -> str:
    """Drafts and promotions not yet announced; records the announced ids."""
    notified, broken = _notified_ids()
    entries = read_inbox()
    draft_count = sum(
        1
        for e in entries
        if e.get("stage") == "draft" and e.get("status") != "rejected"
    )
    promoted = [
        str(e["id"])
        for e in entries
        if e.get("promoted_at")
        and e.get("id")
        and e.get("status") != "rejected"
        and str(e["id"]) not in notified
    ]
    if not draft_count and not promoted:
        return ""
    if promoted or broken:
        current = [
            str(e["id"])
            for e in entries
            if e.get("promoted_at") and e.get("id") and e.get("status") != "rejected"
        ]
        try:
            _notice_path().parent.mkdir(parents=True, exist_ok=True)
            _notice_path().write_text(
                json.dumps({"notified": sorted(notified | set(current))}),
                encoding="utf-8",
            )
        except OSError:
            pass
    return (
        f"Learnings: {draft_count} draft(s), {len(promoted)} auto-promovido(s) "
        f"a {PROMOTE_STAGE} (deshacer: python -m src.learning_capture "
        "--mark <id> rejected)"
    )


def augment_hook_output(raw: str) -> str:
    """Append the pending-review notice to a SessionStart hook JSON payload.

    Returns *raw* unchanged when nothing is pending or the payload is not the
    expected shape, so the existing bootstrap output is never broken.
    """
    count = len(pending())
    try:
        data = json.loads(raw)
        specific = data["hookSpecificOutput"]
        context = specific["additionalContext"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return raw
    if not isinstance(context, str):
        return raw
    notice = _learnings_notice()
    if count == 0 and not notice:
        return raw
    if count:
        context = (
            f"{context}\nAprendizajes pendientes de revisión: {count} "
            "(python -m src.learning_capture --list). "
            "Revísalos con el operador antes de promoverlos."
        )
    if notice:
        context = f"{context}\n{notice}"
    specific["additionalContext"] = context
    return json.dumps(data, ensure_ascii=False)


# --- CLI --------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.learning_capture", description=__doc__
    )
    parser.add_argument("--transcript", type=Path, help="Claude Code .jsonl path")
    parser.add_argument("--list", action="store_true", help="list pending")
    parser.add_argument("--drafts", action="store_true", help="list drafts")
    parser.add_argument(
        "--promote-drafts",
        action="store_true",
        help="promote drafts to lesson-memory rule_candidate (never core_rule)",
    )
    parser.add_argument(
        "--no-ci-gate",
        action="store_true",
        help="TESTS ONLY: skip the local_ci --fast gate of --promote-drafts",
    )
    parser.add_argument("--count", action="store_true", help="count pending")
    parser.add_argument(
        "--mark", nargs=2, metavar=("ID", "STATUS"), help="accepted|rejected"
    )
    parser.add_argument(
        "--augment-hook",
        action="store_true",
        help="stdin SessionStart hook JSON -> same JSON plus pending notice",
    )
    parser.add_argument("--no-model", action="store_true", help="skip Ollama")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.augment_hook:
        raw = sys.stdin.read()
        try:
            print(augment_hook_output(raw))
        except Exception:  # never break the session bootstrap
            print(raw)
        return 0
    if args.count:
        print(len(pending()))
        return 0
    if args.list:
        for entry in pending():
            print(json.dumps(entry, ensure_ascii=False))
        return 0
    if args.drafts:
        for entry in drafts():
            print(json.dumps(entry, ensure_ascii=False))
        return 0
    if args.promote_drafts:
        try:
            summary = promote_drafts(ci_gate=not args.no_ci_gate)
        except (OSError, ValueError, VaultProblem, LockTimeout) as exc:
            print(f"promote-drafts failed: {exc}", file=sys.stderr)
            return 1
        if summary is None:
            print(BUSY_MESSAGE, file=sys.stderr)
            return 1
        print(json.dumps(summary))
        return 0
    if args.mark:
        entry_id, status = args.mark
        if status not in ("accepted", "rejected"):
            print("status must be accepted or rejected", file=sys.stderr)
            return 2
        try:
            outcome, discarded = _mark_detail(entry_id, status)
        except (OSError, ValueError, VaultProblem, LockTimeout) as exc:
            print(f"mark aborted: {exc}", file=sys.stderr)
            return 1
        if outcome == "locked":
            print(BUSY_MESSAGE, file=sys.stderr)
            return 1
        if outcome == "missing":
            print(f"id not found: {entry_id}", file=sys.stderr)
            return 1
        print(json.dumps({"id": entry_id, "status": status, "discarded": discarded}))
        return 0

    transcript: Path | None = args.transcript
    session_id = ""
    if transcript is None:
        try:
            hook = json.loads(sys.stdin.read() or "{}")
        except json.JSONDecodeError:
            hook = {}
        if not isinstance(hook, dict) or not hook.get("transcript_path"):
            print("no transcript: pass --transcript or hook JSON", file=sys.stderr)
            return 2
        transcript = Path(hook["transcript_path"])
        session_id = str(hook.get("session_id") or "")
    session_id = session_id or transcript.stem
    if not transcript.is_file():
        print(f"transcript not found: {transcript}", file=sys.stderr)
        return 1
    model = os.environ.get("FBK_LEARNING_MODEL", DEFAULT_MODEL)
    counts = capture(transcript, session_id, model, use_model=not args.no_model)
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
