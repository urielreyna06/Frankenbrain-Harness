"""Local, source-backed roadmap for the Frankenbrain backlog."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import urlparse

from src.harvest_ip_ledger import STATUSES as IP_STATUSES
from src.harvest_ip_ledger import validate_ledger
from src.harvest_manifest import VERDICTS
from src.learning_capture import mark as mark_learning
from src.read_note import read_note
from src.workspace import resolve_default_vault

ROOT = Path(__file__).resolve().parents[1]
VAULT, _ = resolve_default_vault()
TASKS = ROOT / "specs/003-fbk-discovery-backlog/tasks.md"
REVIEWS = ROOT / "docs/harvest/refresh"
STATUS = ROOT / "docs/esbk-roadmap/status.json"
INBOX_LABEL = "~/.local/state/frankenbrain/learning-inbox.jsonl"
INBOX = Path.home() / ".local/state/frankenbrain/learning-inbox.jsonl"
COLUMNS = ("Backlog", "En creación", "En proceso", "Bloqueado", "Done")
MANUAL_COLUMNS = COLUMNS[:-1]
PUBLIC_FILES = {
    "SOUL.md",
    "AGENTS.md",
    "bin/fbk",
    "hooks/session-start",
}
TASK_RE = re.compile(r"^- \[([ xX])\] T\d+.*?\b(D\d{3}) — (.+)$", re.M)
MAX_BODY = 4096
LEARNING_DECISIONS = ("accepted", "rejected")
STATUS_LOCK = Lock()


def load_status() -> dict[str, str]:
    if not STATUS.exists():
        return {}
    raw = json.loads(STATUS.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or any(
        not re.fullmatch(r"D\d{3}", key) or value not in MANUAL_COLUMNS
        for key, value in raw.items()
    ):
        raise ValueError("status.json inválido")
    return raw


def tasks() -> list[dict[str, str]]:
    source = TASKS.read_text(encoding="utf-8")
    overrides = load_status()
    found = []
    for done, task_id, title in TASK_RE.findall(source):
        if done.lower() == "x":
            column = "Done"
        else:
            column = overrides.get(task_id, "Backlog")
        found.append(
            {
                "id": task_id,
                "title": title.split("; output ")[0],
                "column": column,
                "source": f"specs/003-fbk-discovery-backlog/tasks.md#{task_id.lower()}",
                "checked": done.lower() == "x",
            }
        )
    return found


def harvest() -> list[dict[str, str]]:
    manifest = json.loads(
        read_note(VAULT, "10_Specs/arquitectura/harvest-manifest.json")
    )
    pieces_by_repo = {}
    pieces_by_id = {}
    for piece in manifest["pieces"]:
        repo = (piece.get("source", {}).get("repo") or "").removeprefix("github.com/")
        slug = re.sub(r"[^a-z0-9]+", "-", repo.lower()).strip("-")
        if slug:
            pieces_by_repo.setdefault(slug, []).append(piece)
        pieces_by_id[piece["id"]] = piece
    rows = []
    for path in sorted(REVIEWS.glob("*.md")):
        body = path.read_text(encoding="utf-8")
        heading = body.splitlines()[0].removeprefix("# ")
        verdict_match = re.search(
            r"^(Integrate|Adapt|Reference|Skip)(?:[.:]| como trabajo separado:)\s*(.+)$",
            body,
            re.M,
        )
        verdict = verdict_match.group(1) if verdict_match else "Ver informe"
        reason = (
            verdict_match.group(2)
            if verdict_match
            else "Decisión detallada en la revisión"
        )
        scope_match = re.search(
            r"## Cambios en las áreas pedidas por tasks.md\n(.*?)(?=\n## |\Z)",
            body,
            re.S,
        )
        scope_lines = scope_match.group(1).splitlines() if scope_match else []
        extracted = " ".join(
            line.removeprefix("- ").strip()
            for line in scope_lines
            if line.startswith("- ")
        ) or " ".join(line.strip() for line in scope_lines if line.strip())
        if len(extracted) > 220:
            extracted = extracted[:217].rstrip() + "…"
        matches = pieces_by_repo.get(path.stem, [])
        if not matches and path.stem in pieces_by_id:
            matches = [pieces_by_id[path.stem]]
        local_paths = list(
            dict.fromkeys(
                piece.get("harvest", {}).get("local_path", "")
                for piece in matches
                if piece.get("harvest", {}).get("local_path")
            )
        )
        local = "; ".join(local_paths[:2])
        if len(local_paths) > 2:
            local += f"; +{len(local_paths) - 2} piezas en el manifiesto"
        rows.append(
            {
                "name": heading,
                "verdict": verdict,
                "reason": reason,
                "extracted": extracted or "Ver detalle de capacidades en el informe.",
                "source": f"docs/harvest/refresh/{path.name}",
                "local": local,
            }
        )
    return rows


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _note(relative: str) -> str:
    try:
        return read_note(VAULT, relative)
    except (OSError, ValueError):
        return ""


def _section(text: str, heading: str) -> str:
    match = re.search(
        rf"^##+ {re.escape(heading)}.*?\n(.*?)(?=^## |\Z)", text, re.M | re.S
    )
    return match.group(1) if match else ""


def _clip(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text.replace("`", "").replace("**", "")).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _first_sentence(text: str, limit: int = 170) -> str:
    flat = re.sub(r"\s+", " ", text).strip()
    match = re.match(r"(.+?[.;])(?:\s|$)", flat)
    return _clip(match.group(1) if match else flat, limit)


def architecture_principles(soul: str) -> list[dict[str, str]]:
    found = re.findall(r"^### (P\d+) — (.+?)\n(.*?)(?=^#{2,3} |\Z)", soul, re.M | re.S)
    return [
        {"id": pid, "title": title.strip(), "summary": _first_sentence(body)}
        for pid, title, body in found
    ]


def architecture_hard_limits(agents: str) -> list[str]:
    block = _section(agents, "Safety and scope")
    bullets = re.findall(r"^- (.+?)(?=^- |\Z)", block, re.M | re.S)
    return [_first_sentence(item, 210) for item in bullets]


def table_rows(text: str, columns: tuple[str, ...]) -> list[dict[str, str]]:
    """Rows of markdown tables whose first cell is a `code` name."""
    rows = []
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.lstrip().startswith("|") and re.fullmatch(r"`[^`]+`", cells[0]):
            padded = cells + [""] * len(columns)
            row = {"name": cells[0].strip("`")}
            row.update(
                {key: _clip(padded[i + 1], 160) for i, key in enumerate(columns)}
            )
            rows.append(row)
    return rows


def plain_table_rows(text: str) -> list[dict[str, str]]:
    rows = []
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.lstrip().startswith("|") and len(cells) >= 2:
            if cells[0] in {"Agent", ""} or set(cells[0]) <= {"-", ":", " "}:
                continue
            rows.append({"name": _clip(cells[0], 60), "role": _clip(cells[-1], 160)})
    return rows


def hook_entries(path: Path) -> list[dict[str, object]]:
    try:
        raw = json.loads(_text(path))["hooks"]
        entries = []
        for event, groups in raw.items():
            for group in groups:
                for hook in group.get("hooks", []):
                    command = str(hook.get("command", ""))
                    script = re.search(r"hooks/([\w.\-]+)(?:\"\s*(\w+))?", command)
                    module = re.search(r"-m (src\.\w+)", command)
                    if script:
                        label = "hooks/" + script.group(1)
                        label += f" {script.group(2)}" if script.group(2) else ""
                    else:
                        label = module.group(1) if module else _clip(command, 80)
                    entries.append(
                        {
                            "event": event,
                            "matcher": group.get("matcher", ""),
                            "command": label,
                            "timeout": hook.get("timeout"),
                        }
                    )
        return entries
    except (ValueError, KeyError, AttributeError, TypeError):
        return []


def bridge_modules(src: Path) -> list[dict[str, str]]:
    modules = []
    for path in sorted(src.glob("*.py")):
        if path.name == "__init__.py":
            continue
        try:
            doc = ast.get_docstring(ast.parse(_text(path))) or ""
        except SyntaxError:
            doc = ""
        modules.append(
            {"name": path.stem, "doc": _clip(doc.splitlines()[0], 140) if doc else ""}
        )
    return modules


def _repo_key(repo: str) -> str:
    """Normalize a manifest ``source.repo`` to ``owner/repo`` (lowercase).

    Several pieces of one repo cite different paths, e.g.
    ``github.com/Jwuthri/Tracely-ai (sdk/...)``; they are one repository."""
    match = re.search(r"([\w.-]+)/([\w.-]+)", repo.removeprefix("github.com/"))
    if not match:
        return repo.strip().lower()
    return f"{match.group(1)}/{match.group(2).removesuffix('.git')}".lower()


def harvest_summary(raw: str) -> dict:
    try:
        pieces = json.loads(raw).get("pieces", [])
    except (ValueError, AttributeError):
        pieces = []
    rows = []
    for piece in pieces if isinstance(pieces, list) else []:
        if not isinstance(piece, dict):
            continue
        origin = piece.get("source") or {}
        info = piece.get("harvest") or {}
        status = str(info.get("status") or "")
        match = re.search(r"\b(Integrate|Adapt|Reference|Skip)\b", status, re.I)
        derived = match.group(1).capitalize() if match else "Sin veredicto"
        explicit = piece.get("verdict")
        if "verdict" in piece and explicit is None:
            verdict = "Sin veredicto"
        elif explicit in VERDICTS:
            verdict = explicit
        else:
            verdict = derived
        repo = str(origin.get("repo") or "").removeprefix("github.com/")
        rows.append(
            {
                "id": str(piece.get("id", "")),
                "kind": str(piece.get("kind") or "sin tipo"),
                "repo": repo,
                "verdict": verdict,
                "local": str(info.get("local_path") or ""),
                "adopted": info.get("adopted"),
                "gap": bool(piece.get("provenance_gap")),
            }
        )

    def count(key: str) -> dict[str, int]:
        found: dict[str, int] = {}
        for row in rows:
            found[str(row[key])] = found.get(str(row[key]), 0) + 1
        return dict(sorted(found.items(), key=lambda pair: (-pair[1], pair[0])))

    return {
        "total": len(rows),
        "repos": len({_repo_key(row["repo"]) for row in rows if row["repo"]}),
        "by_verdict": count("verdict"),
        "by_kind": count("kind"),
        "adopted": sum(row["adopted"] is not None for row in rows),
        "provenance_gaps": sum(row["gap"] for row in rows),
        "pieces": rows,
    }


def ip_ledger_summary(raw: str) -> dict:
    """Ledger of harvest proposals; tolerant to a missing or invalid file."""
    empty = {
        "available": False,
        "total": 0,
        "by_status": {status: 0 for status in IP_STATUSES},
        "by_repo": {},
        "ips": [],
        "notes_with_harvest": 0,
        "repos_with_harvest_note": 0,
    }
    try:
        ips = validate_ledger(json.loads(raw))
    except (ValueError, TypeError):
        return empty
    by_status = {status: 0 for status in IP_STATUSES}
    by_repo: dict[str, dict[str, int]] = {}
    for item in ips:
        by_status[item.status] += 1
        counts = by_repo.setdefault(item.repo, {})
        counts[item.status] = counts.get(item.status, 0) + 1
    return {
        "available": True,
        "total": len(ips),
        "by_status": by_status,
        "by_repo": dict(sorted(by_repo.items())),
        "ips": [
            {
                "id": item.id,
                "repo": item.repo,
                "title": item.title,
                "status": item.status,
                "evidence": list(item.evidence),
                "notes": item.notes,
                "note": item.harvest_note,
            }
            for item in ips
        ],
        "notes_with_harvest": len({item.harvest_note for item in ips}),
        "repos_with_harvest_note": len(by_repo),
    }


def _evidence_name(ref: object) -> str | None:
    """File name (and line) of an evidence_ref; never the transcript path."""
    if not isinstance(ref, str) or not ref:
        return None
    return re.split(r"[\\/]", ref)[-1] or None


def pending_learnings(path: Path) -> list[dict]:
    """Text-only view of pending inbox entries for the board."""
    items = []
    for line in _text(path).splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("status") != "pending":
            continue
        items.append(
            {
                "id": entry.get("id"),
                "created_at": entry.get("created_at"),
                "tipo": entry.get("tipo"),
                "regla": entry.get("regla"),
                "porque": entry.get("porque"),
                "cita": entry.get("cita"),
                "evidencia": _evidence_name(entry.get("evidence_ref")),
            }
        )
    return items


def learning_inbox(path: Path) -> dict:
    try:
        # Same rule as learning_capture.pending(): accepted/rejected lines stay
        # in the inbox but are not pending.
        pending = 0
        for line in _text(path).splitlines():
            try:
                pending += json.loads(line).get("status") == "pending"
            except (ValueError, AttributeError):
                continue
        return {
            "exists": path.is_file(),
            "pending": pending if path.is_file() else None,
            "items": pending_learnings(path),
        }
    except OSError:
        return {"exists": False, "pending": None, "items": []}


def upstreams(folder: Path) -> dict:
    """Pending upstream updates (lista + revisar) from the newest report."""
    missing = {"available": False, "date": None, "pending": None}
    try:
        latest = max(folder.glob("*.json"), key=lambda p: p.name, default=None)
        if latest is None:
            return missing
        counts = json.loads(_text(latest))["counts"]
        return {
            "available": True,
            "date": latest.stem,
            "pending": counts.get("lista", 0) + counts.get("revisar", 0),
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return missing


def architecture() -> dict:
    manifest = "10_Specs/arquitectura/harvest-manifest.json"
    ledger = "10_Specs/arquitectura/harvest-ip-ledger.json"
    agents = _note("30_Skills/agents-index.md")
    skills = _note("30_Skills/skills-index.md")
    return {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "principles": architecture_principles(_text(ROOT / "SOUL.md")),
        "hard_limits": architecture_hard_limits(_text(ROOT / "AGENTS.md")),
        "harvest": harvest_summary(_note(manifest)),
        "ip_ledger": {
            **ip_ledger_summary(_note(ledger)),
            "refresh_reviews": len(list(REVIEWS.glob("*.md"))),
        },
        "bridges": bridge_modules(ROOT / "src"),
        "skills": table_rows(_section(skills, "Skills"), ("when",)),
        "agents": table_rows(_section(agents, "Workspace Agents"), ("role", "when")),
        "operators": plain_table_rows(_section(agents, "Operators")),
        "hooks": {
            "claude": hook_entries(ROOT / "hooks/hooks.json"),
            "codex": hook_entries(ROOT / "hooks/codex-hooks.json"),
        },
        "learning_inbox": {"path": INBOX_LABEL, **learning_inbox(INBOX)},
        "upstreams": upstreams(ROOT / "docs/healthchecks/upstreams"),
        "sources": {
            "Qué es, objetivo y principios": "SOUL.md",
            "Hard stops": "AGENTS.md",
            "Hooks": "hooks/hooks.json, hooks/codex-hooks.json",
            "Recursos consumidos": f"vault/{manifest}",
            "Propuestas de harvest": f"vault/{ledger}",
            "Bridges": "src/*.py (docstring de la primera línea)",
            "Skills": "vault/30_Skills/skills-index.md",
            "Agentes y harnesses": "vault/30_Skills/agents-index.md",
            "Aprendizajes pendientes": INBOX_LABEL,
            "Diagramas y ciclo": "texto fijo (SOUL, 11_ORQUESTACION, 12_HOOKS)",
        },
    }


def snapshot() -> dict:
    items = tasks()
    try:
        history = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-C",
                str(ROOT),
                "log",
                "-8",
                "--format=%h|%as|%s",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        activity = [line.split("|", 2) for line in history.stdout.splitlines()]
    except (OSError, subprocess.SubprocessError):
        activity = []
    return {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tasks": items,
        "counts": {
            column: sum(item["column"] == column for item in items)
            for column in COLUMNS
        },
        "harvest": harvest(),
        "activity": activity,
        "architecture": architecture(),
    }


def set_status(task_id: str, column: str) -> None:
    if column not in COLUMNS or task_id not in {item["id"] for item in tasks()}:
        raise ValueError("ID o columna inválida")
    if next(item for item in tasks() if item["id"] == task_id)["checked"]:
        raise ValueError("Una tarea marcada Done se cambia en tasks.md")
    if column == "Done":
        raise ValueError("Done requiere marcar la tarea y su evidencia en tasks.md")
    with STATUS_LOCK:
        current = load_status()
        updated = {**current, task_id: column}
        STATUS.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=STATUS.parent, delete=False
        ) as temporary:
            json.dump(updated, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
            temporary_path = Path(temporary.name)
        try:
            os.replace(temporary_path, STATUS)
        finally:
            temporary_path.unlink(missing_ok=True)


class RoadmapHandler(BaseHTTPRequestHandler):
    def _is_local_host(self) -> bool:
        host = self.headers.get("Host", "")
        return host in {
            f"127.0.0.1:{self.server.server_port}",
            f"localhost:{self.server.server_port}",
        }

    def do_GET(self) -> None:
        if not self._is_local_host():
            self.send_error(403, "Host local requerido")
            return
        route = urlparse(self.path).path
        if route == "/":
            payload = (ROOT / "docs/esbk-roadmap/index.html").read_bytes()
            content_type = "text/html; charset=utf-8"
        elif route == "/data.json":
            payload = json.dumps(snapshot(), ensure_ascii=False).encode("utf-8")
            content_type = "application/json; charset=utf-8"
        elif route.startswith("/file/"):
            relative = route.removeprefix("/file/")
            if relative == "vault/00_System/session-pack.md":
                payload = read_note(VAULT, "00_System/session-pack.md").encode("utf-8")
            else:
                if (
                    not (
                        relative in PUBLIC_FILES
                        or (
                            relative.startswith(("docs/", "specs/"))
                            and Path(relative).suffix == ".md"
                        )
                    )
                    or ".." in Path(relative).parts
                ):
                    self.send_error(404)
                    return
                source = (ROOT / relative).resolve()
                if not source.is_relative_to(ROOT) or not source.is_file():
                    self.send_error(404)
                    return
                payload = source.read_bytes()
            content_type = "text/plain; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:
        if self.path not in {"/status", "/learning"}:
            self.send_error(404)
            return
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if (
            not self._is_local_host()
            or (origin and origin != f"http://{host}")
            or self.headers.get("Content-Type", "").split(";")[0] != "application/json"
        ):
            self.send_error(403, "Origen local requerido")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise ValueError("Tamaño de solicitud inválido")
            data = json.loads(self.rfile.read(length))
            if self.path == "/learning":
                self._learning(data)
                return
            if not isinstance(data, dict) or set(data) != {"id", "column"}:
                raise ValueError("Solicitud inválida")
            set_status(data["id"], data["column"])
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            self.send_error(400, str(error))
            return
        self.send_response(204)
        self.end_headers()

    def _learning(self, data: object) -> None:
        if (
            not isinstance(data, dict)
            or set(data) != {"id", "status"}
            or not isinstance(data["id"], str)
            or data["status"] not in LEARNING_DECISIONS
        ):
            raise ValueError("Solicitud inválida")
        with STATUS_LOCK:
            found = mark_learning(data["id"], data["status"])
        if not found:
            self.send_error(404, "Aprendizaje no encontrado")
            return
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Serve the local esbk-roadmap")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port debe estar entre 1 y 65535")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), RoadmapHandler)
    print(f"esbk-roadmap: http://127.0.0.1:{args.port}/", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
