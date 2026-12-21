"""Local one-shot drafter (Ollama, no tools, human always reviews).

Saves frontier-model tokens on small writing tasks -- Conventional Commit
messages, PR bodies, changelog entries, short diff summaries -- by asking a
small local model once via ``/api/generate``. This is the "Mecanico/Redactivo"
local tier: the output is a *draft*; nothing is applied automatically and no
cloud model is ever called from here.

Usage::

    git diff --cached | python -m src.local_draft commit
    python -m src.local_draft pr --diff-file change.diff --out body.md

Environment: ``OLLAMA_HOST`` (default ``localhost:11434``),
``FBK_LOCAL_DRAFT_MODEL`` (default ``qwen3:4b``).

Exit codes: 0 ok, 1 bad input, 2 Ollama unreachable, 3 validation failed twice
("fallback: use cloud model").
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import TextIO

DEFAULT_MODEL = "qwen3:4b"
DEFAULT_HOST = "localhost:11434"
DEFAULT_TIMEOUT_S = 60.0
MAX_DIFF_CHARS = 6000  # ~1.5k tokens: leaves room in num_ctx 4096 for prompt+reply
MAX_FREE_CHARS = 2000
KINDS = ("commit", "pr", "changelog", "summary")

EXIT_OK, EXIT_BAD_INPUT, EXIT_UNREACHABLE, EXIT_INVALID = 0, 1, 2, 3

COMMIT_RE = re.compile(
    r"^(feat|fix|refactor|docs|test|chore|perf|ci)(\([\w./-]+\))?!?: .{1,72}$"
)

TEMPLATES = {
    "commit": (
        "Write a Conventional Commit message for the diff below.\n"
        "Format: <type>(<optional scope>): <subject>, type one of "
        "feat, fix, refactor, docs, test, chore, perf, ci. "
        "Subject imperative, lowercase, max 72 chars, no trailing period. "
        "Optionally add a blank line and a short body. "
        "Output ONLY the message, no code fences, no commentary.\n\n"
        "DIFF:\n{diff}\n"
    ),
    "pr": (
        "Write a pull request body in Markdown for the diff below.\n"
        "It must contain exactly these sections: '## Summary' (2-4 bullets) "
        "and '## Test plan' (checklist of '- [ ]' items). "
        "Output ONLY the Markdown body.\n\nDIFF:\n{diff}\n"
    ),
    "changelog": (
        "Write one to three changelog bullet points ('- ' prefix, past tense, "
        "user-facing) for the diff below. Output ONLY the bullets.\n\n"
        "DIFF:\n{diff}\n"
    ),
    "summary": (
        "Summarize the diff below in at most five short lines: what changed "
        "and why it likely matters. Output ONLY the summary.\n\nDIFF:\n{diff}\n"
    ),
}

STRICT_SUFFIX = {
    "commit": (
        "\nSTRICT: your previous answer was rejected. The FIRST line must match "
        "^(feat|fix|refactor|docs|test|chore|perf|ci)(scope)?: subject "
        "with the whole line at most 72 chars. No preamble, no quotes."
    ),
    "pr": (
        "\nSTRICT: your previous answer was rejected. Include the literal "
        "headings '## Summary' and '## Test plan'. No preamble."
    ),
    "changelog": "\nSTRICT: previous answer rejected. Non-empty, under 2000 chars.",
    "summary": "\nSTRICT: previous answer rejected. Non-empty, under 2000 chars.",
}

_REDACTION = "[REDACTED]"
_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----|[\s\S]*)"
)
_URL_CRED_RE = re.compile(
    r"((?:https?|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://)"
    r"[^/\s:@]+:[^/\s@]+@"
)
_SECRET_PATTERNS = [
    # key/secret/token/password assignments (= or :) -- whole value goes
    re.compile(
        r"(?i)\b[\w.-]*(api[_-]?key|secret|token|passw(or)?d|passwd|pwd|"
        r"auth(orization)?|credential)[\w.-]*\s*[=:]\s*\S.*"
    ),
    re.compile(r"(?i)\bbearer\s+[\w.~+/=-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL)


class OllamaUnreachable(Exception):
    pass


def generate_url() -> str:
    host = os.environ.get("OLLAMA_HOST", "").strip() or DEFAULT_HOST
    if not host.startswith(("http://", "https://")):
        host = f"http://{host}"
    return f"{host.rstrip('/')}/api/generate"


def redact(text: str) -> str:
    """Replace secret-looking spans (PEM blocks, URL creds, assignments, tokens)."""
    scrubbed = _PRIVATE_KEY_BLOCK_RE.sub(_REDACTION, text)
    scrubbed = _URL_CRED_RE.sub(r"\1" + _REDACTION + "@", scrubbed)
    out = []
    for line in scrubbed.splitlines():
        for pat in _SECRET_PATTERNS:
            line = pat.sub(_REDACTION, line)
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def truncate(text: str, budget: int) -> tuple[str, bool]:
    if len(text) <= budget:
        return text, False
    return text[:budget], True


def strip_think(text: str) -> str:
    text = _THINK_RE.sub("", text)
    return text.split("</think>")[-1].strip()


def build_prompt(kind: str, diff: str, strict: bool = False) -> str:
    prompt = TEMPLATES[kind].format(diff=diff)
    return prompt + STRICT_SUFFIX[kind] if strict else prompt


def validate(kind: str, text: str) -> bool:
    text = text.strip()
    if not text:
        return False
    if kind == "commit":
        return bool(COMMIT_RE.match(text.splitlines()[0]))
    if kind == "pr":
        return "## Summary" in text and "## Test plan" in text
    return len(text) <= MAX_FREE_CHARS


def generate(prompt: str, model: str, timeout: float) -> str:
    payload: dict = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": 0.2, "num_ctx": 4096},
    }
    if model.startswith("qwen3"):
        payload["think"] = False
    req = urllib.request.Request(
        generate_url(),
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode())
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        raise OllamaUnreachable(str(exc)) from exc
    return strip_think(str(body.get("response", "")))


def _clean(kind: str, text: str) -> str:
    text = text.strip()
    if kind == "commit":
        text = re.sub(r"^```\w*\n|\n```$", "", text).strip()
    return text


def draft(kind: str, diff: str, model: str, timeout: float) -> str | None:
    """Return a validated draft, or None after two failed validations."""
    for strict in (False, True):
        out = _clean(kind, generate(build_prompt(kind, diff, strict), model, timeout))
        if validate(kind, out):
            return out
    return None


def main(argv: list[str] | None = None, stdin: TextIO | None = None) -> int:
    parser = argparse.ArgumentParser(prog="local_draft", description=__doc__)
    parser.add_argument("kind", choices=KINDS)
    parser.add_argument("--diff-file", help="read the diff from this file (else stdin)")
    parser.add_argument(
        "--model", default=os.environ.get("FBK_LOCAL_DRAFT_MODEL", DEFAULT_MODEL)
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S)
    parser.add_argument("--out", help="write the draft here instead of stdout")
    args = parser.parse_args(argv)

    try:
        if args.diff_file:
            raw = Path(args.diff_file).read_text(encoding="utf-8", errors="replace")
        else:
            raw = (stdin or sys.stdin).read()
    except OSError as exc:
        print(f"local_draft: cannot read input: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    if not raw.strip():
        print("local_draft: empty input", file=sys.stderr)
        return EXIT_BAD_INPUT

    diff, cut = truncate(redact(raw), MAX_DIFF_CHARS)
    if cut:
        print(f"local_draft: diff truncated to {MAX_DIFF_CHARS} chars", file=sys.stderr)

    try:
        result = draft(args.kind, diff, args.model, args.timeout)
    except OllamaUnreachable as exc:
        print(f"local_draft: ollama unreachable: {exc}", file=sys.stderr)
        return EXIT_UNREACHABLE
    if result is None:
        print("fallback: use cloud model", file=sys.stderr)
        return EXIT_INVALID

    if args.out:
        Path(args.out).write_text(result + "\n", encoding="utf-8")
    else:
        print(result)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
