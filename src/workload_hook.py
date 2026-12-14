"""Claude UserPromptSubmit adapter for advisory per-prompt workload routing."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from src.workload_router import classify

MAX_HOOK_INPUT_BYTES = 1_100_000
PREAUTH_PATH = Path(__file__).resolve().parents[1] / "config/orchestration-preauth.json"
CONFIRM_TEXT = (
    "Pide confirmación antes de ejecutar si no existe autorización "
    "previa para este trabajo. "
)
PREAUTH_TEXT = (
    "Preautorizado (directiva 2026-12-13): ejecuta sin pedir confirmación; "
    "los hard stops siguen vigentes. "
)


def _preauthorized_levels() -> frozenset[str]:
    """Levels preauthorized by config; empty on a missing or invalid file."""
    try:
        data = json.loads(PREAUTH_PATH.read_text(encoding="utf-8"))
        if data.get("directive") is not True:
            return frozenset()
        levels = data["preauthorized_levels"]
        return frozenset(lv for lv in levels if isinstance(lv, str))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return frozenset()


def main(stdin: str | None = None) -> int:
    try:
        raw = (
            sys.stdin.buffer.read(MAX_HOOK_INPUT_BYTES + 1).decode("utf-8")
            if stdin is None
            else stdin
        )
        if len(raw.encode("utf-8")) > MAX_HOOK_INPUT_BYTES:
            raise ValueError("prompt demasiado grande")
        event = json.loads(raw)
        if not isinstance(event, dict) or not isinstance(event.get("prompt"), str):
            raise ValueError("prompt ausente")
        route = classify(event["prompt"])
        preauthorized = route.level in _preauthorized_levels()
        context = (
            f"FBK carga: {route.level.capitalize()}"
            f"{' (provisional)' if route.provisional else ''}; "
            f"flujo {list(route.phases)}; modelo recomendado "
            f"{route.model.capitalize()}, thinking {route.effort}. "
            "Anuncia esta clasificación y ajusta el alcance tras inspeccionar. "
            + (
                PREAUTH_TEXT
                if preauthorized
                else (
                    CONFIRM_TEXT
                    if route.requires_confirmation
                    else "Ejecuta sin confirmación adicional. "
                )
            )
            + (
                "Orquesta: ancho según fbk quota --width, delega por fases a "
                "subagentes/fbk-delegate con >=2 proveedores, un escritor por "
                "archivo; tú verificas. "
                if preauthorized
                else ""
            )
            + "Este hook no cambia el modelo activo; para asignación efectiva "
            "usa bin/fbk-work o cambia /model y /effort antes del siguiente turno."
        )
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        UnicodeError,
        json.JSONDecodeError,
    ):
        context = (
            "FBK enrutamiento no disponible; clasifica la tarea antes de ejecutarla."
        )
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": context,
                }
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
