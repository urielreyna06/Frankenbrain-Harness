"""Render the didactic inventory from the current manifest and local sources."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from src._vault import resolve_note
from src.capability_catalog import discover_capabilities
from src.harvest_manifest import Piece, load_manifest, piece_status
from src.vault_resolve import resolve_vault_arg
from src.write_note import write_note

NOTE_PATH = "00_Frankenbrain/10_INVENTARIO.md"
MANIFEST_PATH = "10_Specs/arquitectura/harvest-manifest.json"
PLUGIN_ALIASES = {"everything-claude-code": "ecc"}
VERDICTS = frozenset({"Integrate", "Adapt", "Reference", "Skip"})
COMMAND_LIMIT = 120
INTRO = (
    "---\ntitle: Inventario generado\ntype: inventory\n"
    "tags: [inventory, generated]\n---\n\n# Inventario generado\n\n"
    "> Generado por `bin/fbk manual_inventory --write`. No editar a mano: "
    "se regenera desde las fuentes. Comprobación: "
    "`bin/fbk manual_inventory --check`.\n"
)


def _cell(value: object) -> str:
    return (
        str(value if value is not None else "—").replace("|", "\\|").replace("\n", " ")
    )


def _table(headers: tuple[str, ...], rows: list[tuple[object, ...]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    lines.extend(
        "| " + " | ".join(_cell(value) for value in row) + " |" for row in rows
    )
    return "\n".join(lines)


def _installed_plugins(path: Path) -> dict[str, str] | None:
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    plugins = data["plugins"]
    if not isinstance(plugins, dict):
        raise ValueError("plugins must be an object")
    return {
        key.split("@", 1)[0]: versions[0]["version"]
        for key, versions in plugins.items()
        if isinstance(versions, list) and versions
    }


def _installation(piece: Piece, plugins: dict[str, str] | None) -> str:
    if piece.kind != "plugin":
        return "—"
    installed = plugins or {}
    version = installed.get(piece.id) or installed.get(PLUGIN_ALIASES.get(piece.id, ""))
    if version is None:
        return "no instalado"
    pin = (piece.source.pin or "").split(" ", 1)[0]
    return version if version == pin else f"DRIFT ({version})"


def _mermaid_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _hierarchy(pieces: list[Piece]) -> str:
    lines = ["```mermaid", "flowchart TD", '    fbk["FBK core"]']
    for kind_index, kind in enumerate(sorted({p.kind for p in pieces})):
        kind_id = f"kind_{kind_index}_{re.sub(r'[^A-Za-z0-9_]', '_', kind)}"
        lines.extend(
            [
                f'    subgraph {kind_id}["{_mermaid_label(kind)}"]',
                "        direction TB",
            ]
        )
        for piece_index, piece in enumerate(
            sorted((p for p in pieces if p.kind == kind), key=lambda p: p.id)
        ):
            node_id = f"piece_{kind_index}_{piece_index}_{re.sub(r'[^A-Za-z0-9_]', '_', piece.id)}"
            lines.append(f'        {node_id}["{_mermaid_label(piece.id)}"]')
        lines.extend(["    end", f"    fbk --> {kind_id}"])
    return "\n".join([*lines, "```"])


def _piece_rows(
    pieces: list[Piece], plugins: dict[str, str] | None
) -> list[tuple[object, ...]]:
    return [
        (
            p.id,
            p.kind,
            p.source.repo,
            p.source.pin,
            _installation(p, plugins),
            p.source.license,
            piece_status(p),
        )
        for p in sorted(pieces, key=lambda item: (item.kind, item.id))
    ]


def _review(path: Path) -> tuple[str, str, str, str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    title = lines[0] if lines else ""
    match = re.match(r"^# (D\d+) — Revisión upstream (.+)$", title)
    review_id, upstream = match.groups() if match else (path.stem, "?")
    verdict = "?"
    for index, line in enumerate(lines):
        if not line.startswith("## Veredicto"):
            continue
        answer = next((item.strip() for item in lines[index + 1 :] if item.strip()), "")
        word = answer.split(maxsplit=1)[0].strip(".:*") if answer else ""
        verdict = word if word in VERDICTS else "?"
        break
    return review_id, upstream, verdict, path.name


def _reviews(core: Path) -> list[tuple[str, str, str, str]]:
    return sorted(
        (_review(path) for path in (core / "docs/harvest/refresh").glob("*.md")),
        key=lambda row: (row[0], row[3]),
    )


def _hook_rows(core: Path) -> list[tuple[object, ...]]:
    path = core / "hooks/hooks.json"
    if not path.is_file():
        return []
    rows = []
    for event, groups in json.loads(path.read_text(encoding="utf-8"))["hooks"].items():
        for group in groups:
            for hook in group.get("hooks", []):
                command = hook.get("command", "")
                if len(command) > COMMAND_LIMIT:
                    command = command[: COMMAND_LIMIT - 1] + "…"
                rows.append(
                    (
                        event,
                        group.get("matcher", "—"),
                        command,
                        hook.get("timeout", "—"),
                    )
                )
    return sorted(rows, key=lambda row: tuple(str(value) for value in row))


def _spec_rows(core: Path) -> list[tuple[str, str, str]]:
    rows = []
    for path in sorted((core / "specs").glob("*/spec.md")):
        lines = path.read_text(encoding="utf-8").splitlines()
        title = lines[0] if lines else ""
        title = re.sub(r"^# (?:Feature Specification: )?", "", title)
        status = next(
            (
                line.split(":", 1)[1].strip()
                for line in lines
                if line.startswith("**Status**:")
            ),
            "?",
        )
        rows.append((path.parent.name, title, status or "?"))
    return rows


def _summary(
    pieces: list[Piece],
    plugins: dict[str, str] | None,
    reviews: list[tuple[str, str, str, str]],
    capabilities: list,
    hooks: list[tuple[object, ...]],
    specs: list[tuple[str, str, str]],
) -> str:
    statuses = Counter(piece_status(piece) for piece in pieces)
    verdicts = Counter(row[2] for row in reviews)
    lines = [
        f"- Piezas: {len(pieces)}",
        *[f"- {status}: {statuses[status]}" for status in sorted(statuses)],
        f"- DRIFT: {sum(_installation(piece, plugins).startswith('DRIFT') for piece in pieces)}",
        *[
            f"- Veredicto {verdict}: {verdicts[verdict]}"
            for verdict in sorted(verdicts)
        ],
        f"- Skills: {sum(cap.kind == 'skill' for cap in capabilities)}",
        f"- Agentes: {sum(cap.kind == 'agent' for cap in capabilities)}",
        f"- Hooks: {len(hooks)}",
        f"- Specs: {len(specs)}",
    ]
    if plugins is None:
        lines.append("- Plugins instalados: archivo ausente")
    return "\n".join(lines)


def render_inventory(vault: Path, core: Path, plugins_json: Path) -> str:
    """Return a stable Markdown inventory built from the supplied sources."""
    pieces = load_manifest(resolve_note(vault, MANIFEST_PATH))
    plugins = _installed_plugins(plugins_json)
    reviews = _reviews(core)
    capabilities = sorted(
        (cap for cap in discover_capabilities(vault) if cap.kind in {"skill", "agent"}),
        key=lambda cap: (cap.kind, cap.id),
    )
    hooks = _hook_rows(core)
    specs = _spec_rows(core)
    sections = [
        ("Jerarquía del plugin", _hierarchy(pieces)),
        (
            "Piezas cosechadas",
            _table(
                ("Pieza", "Tipo", "Upstream", "Pin", "Instalado", "Licencia", "Estado"),
                _piece_rows(pieces, plugins),
            ),
        ),
        (
            "Revisiones upstream",
            _table(("D", "Upstream", "Veredicto", "Archivo"), reviews),
        ),
        (
            "Skills y agentes",
            _table(
                ("ID", "Tipo", "Ruta"),
                [(cap.id, cap.kind, cap.path) for cap in capabilities],
            ),
        ),
        (
            "Hooks del plugin FBK",
            _table(("Evento", "Matcher", "Comando", "Timeout"), hooks),
        ),
        ("Specs", _table(("Spec", "Título", "Estado"), specs)),
        ("Resumen", _summary(pieces, plugins, reviews, capabilities, hooks, specs)),
    ]
    return (
        INTRO
        + "\n"
        + "\n\n".join(f"## {name}\n\n{body}" for name, body in sections)
        + "\n"
    )


def _sections(content: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for chunk in re.split(r"(?=^## )", content, flags=re.MULTILINE):
        if chunk.startswith("## "):
            result[chunk.splitlines()[0]] = chunk.rstrip()
    return result


def _check(vault: Path, expected: str) -> int:
    path = resolve_note(vault, NOTE_PATH)
    if not path.is_file():
        print(f"MISSING: {NOTE_PATH}")
        return 1
    actual = path.read_text(encoding="utf-8")
    if actual == expected:
        return 0
    old_intro = re.split(r"(?=^## )", actual, maxsplit=1, flags=re.MULTILINE)[0]
    new_intro = re.split(r"(?=^## )", expected, maxsplit=1, flags=re.MULTILINE)[0]
    if old_intro != new_intro:
        print("STALE: # Inventario generado")
    old_sections, new_sections = _sections(actual), _sections(expected)
    for heading in sorted(new_sections.keys() | old_sections.keys()):
        if old_sections.get(heading) != new_sections.get(heading):
            print(f"STALE: {heading}")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate or check the vault inventory."
    )
    parser.add_argument("--vault", type=Path)
    parser.add_argument(
        "--core", type=Path, default=Path(__file__).resolve().parent.parent
    )
    parser.add_argument(
        "--plugins-json",
        type=Path,
        default=Path.home() / ".claude/plugins/installed_plugins.json",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    vault = resolve_vault_arg(str(args.vault) if args.vault else None)
    try:
        rendered = render_inventory(vault, args.core, args.plugins_json)
        if args.check:
            return _check(vault, rendered)
        if args.write:
            print(f"Written: {write_note(vault, NOTE_PATH, rendered, force=True)}")
            return 0
        print(rendered, end="")
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
