"""Classify one prompt before choosing the FBK workflow and model."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

LEVELS = ("trivial", "leve", "moderado", "complejo", "critico")
PROFILE_PATH = Path(__file__).resolve().parents[1] / "config/workload-routing.json"
MAX_PROMPT_BYTES = 1_000_000
SIGNALS = {
    "regression": {"none": 0, "local": 1, "cross": 3, "high": 4},
    "tests": {"none": 0, "focal": 1, "integration": 2, "e2e": 3, "full": 4},
    "design": {"none": 0, "local": 1, "one": 2, "several": 3, "architecture": 4},
    "data_infra": {"none": 0, "local": 2, "sensitive": 3, "production": 4},
}
PATH_RE = re.compile(r"(?:^|\s)([\w./-]+\.[A-Za-z0-9]+)(?=\s|$)")
RISK_PATTERNS = (
    (4, re.compile(r"\b(producci[oó]n|irreversib\w*|borrar datos)\b", re.I)),
    (
        3,
        re.compile(
            r"\b(auth|autenticaci[oó]n|permisos|secretos|infraestructura|arquitectura)\b",
            re.I,
        ),
    ),
    (
        2,
        re.compile(
            r"\b(api|endpoint|base de datos|contrato p[uú]blico|datos de usuario)\b",
            re.I,
        ),
    ),
)
TRIVIAL_RE = re.compile(r"\b(texto|typo|css|visual|bot[oó]n|pixeles|px)\b", re.I)


@dataclass(frozen=True)
class RouteDecision:
    input_sha256: str
    level: str
    model: str
    effort: str
    tokens: int
    phases: tuple[int, ...]
    estimated_files: int | None
    provisional: bool
    override: str | None
    requires_confirmation: bool
    evidence: tuple[str, ...]

    def as_payload(self) -> dict[str, Any]:
        payload = asdict(self)
        return {**payload, "phases": list(self.phases), "evidence": list(self.evidence)}


def _profile(path: Path = PROFILE_PATH) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise ValueError("workload profile: version inválida")
    levels = raw.get("levels")
    if not isinstance(levels, dict) or set(levels) != set(LEVELS):
        raise ValueError("workload profile: niveles inválidos")
    for level, item in levels.items():
        if not isinstance(item, dict) or set(item) != {
            "model",
            "effort",
            "tokens",
            "phases",
        }:
            raise ValueError(f"workload profile: {level} inválido")
        if (
            not isinstance(item["model"], str)
            or item["model"] not in {"haiku", "sonnet", "opus"}
            or not isinstance(item["effort"], str)
            or item["effort"] not in {"low", "medium", "high", "max"}
            or type(item["tokens"]) is not int
            or item["tokens"] <= 0
            or not isinstance(item["phases"], list)
            or any(
                type(phase) is not int or phase not in range(7)
                for phase in item["phases"]
            )
            or 0 not in item["phases"]
            or 5 not in item["phases"]
        ):
            raise ValueError(f"workload profile: {level} inválido")
    return levels


def _file_level(count: int) -> int:
    if count <= 3:
        return 1
    if count <= 5:
        return 2
    if count <= 12:
        return 3
    return 4


def _validated_signals(signals: dict[str, str] | None) -> dict[str, str]:
    observed = {} if signals is None else signals
    if not isinstance(observed, dict) or set(observed) - set(SIGNALS):
        raise ValueError("signals inválidas")
    for name, value in observed.items():
        if not isinstance(value, str) or value not in SIGNALS[name]:
            raise ValueError(f"signal {name} inválida")
    return observed


def classify(
    prompt: str,
    *,
    files: int | None = None,
    signals: dict[str, str] | None = None,
    override: str | None = None,
) -> RouteDecision:
    """Use the highest observed signal; unknown scope starts at Moderado."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt debe ser texto no vacío")
    if files is not None and (type(files) is not int or files < 1):
        raise ValueError("files debe ser un entero positivo")
    if override is not None and override not in LEVELS:
        raise ValueError("level inválido")
    observed = _validated_signals(signals)
    mentioned = len(set(PATH_RE.findall(prompt)))
    estimated = files if files is not None else mentioned or None
    provisional = files is None
    index = _file_level(estimated) if estimated is not None else 2
    evidence = [f"archivos={estimated if estimated is not None else 'desconocido'}"]
    if (
        estimated == 1
        and TRIVIAL_RE.search(prompt)
        and all(SIGNALS[name][value] == 0 for name, value in observed.items())
    ):
        index = 0
    risk_floor = 0
    for level, pattern in RISK_PATTERNS:
        if pattern.search(prompt):
            risk_floor = level
            evidence.append(f"riesgo textual>={LEVELS[level]}")
            break
    for name, value in observed.items():
        signal_level = SIGNALS[name][value]
        index = max(index, signal_level)
        evidence.append(f"{name}={value}")
    if override is not None:
        index = LEVELS.index(override)
    index = max(index, risk_floor)
    # Explicit data/infra and regression risk cannot be lowered by override.
    for name in ("data_infra", "regression"):
        if name in observed:
            index = max(index, SIGNALS[name][observed[name]])
    level = LEVELS[index]
    profile = _profile()[level]
    return RouteDecision(
        input_sha256=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        level=level,
        model=profile["model"],
        effort=profile["effort"],
        tokens=profile["tokens"],
        phases=tuple(profile["phases"]),
        estimated_files=estimated,
        provisional=provisional,
        override=override,
        requires_confirmation=index >= 2,
        evidence=tuple(evidence),
    )


def read_prompt(path: Path) -> str:
    if not path.is_file() or path.stat().st_size > MAX_PROMPT_BYTES:
        raise ValueError("prompt inexistente o demasiado grande")
    return path.read_text(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt-file", type=Path, required=True)
    parser.add_argument("--files", type=int)
    parser.add_argument("--signals", default="{}", help="JSON de señales observadas")
    parser.add_argument("--level", choices=LEVELS)
    args = parser.parse_args(argv)
    try:
        signals = json.loads(args.signals)
        prompt = read_prompt(args.prompt_file)
        route = classify(prompt, files=args.files, signals=signals, override=args.level)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as error:
        print(f"workload_router: {error}", file=sys.stderr)
        return 2
    print(json.dumps(route.as_payload(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
