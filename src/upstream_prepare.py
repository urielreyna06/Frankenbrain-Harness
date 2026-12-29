"""Prepare upstream updates: find newer releases, classify risk, write proposals.

D046 escalon 2 (spec 014). For every pinned GitHub upstream in the harvest
manifest it resolves the latest release (``gh api`` GET only), reads the diff,
raises deterministic risk flags and writes a ready-to-act proposal under
``docs/healthchecks/upstreams/<date>.{md,json}``. Nothing is installed,
updated or committed, and the vault is never written: the proposal commands
are text for the operator.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "docs/healthchecks/upstreams"
MANIFEST_NOTE = "10_Specs/arquitectura/harvest-manifest.json"
GH_TIMEOUT = 30
MAX_SUBJECTS = 20
MAX_FILES = 60

Fetcher = Callable[[str], "tuple[object | None, str | None]"]

VERDICT_ORDER = ("lista", "revisar", "detenida", "sin cambios", "error", "ignorada")

#: Mechanism per manifest piece id (spec 014). ``qwen3:1.7b`` has no GitHub
#: repo so it never reaches this table; ids absent here get ``manual``.
#: kind: claude-plugin | uv-tool | pip | npm | app. ``name`` is the package or
#: plugin name; ``version_cmd`` is the tool's own version check.
MECHANISMS: dict[str, dict[str, str]] = {
    "everything-claude-code": {
        "kind": "claude-plugin",
        "name": "ecc@ecc",
        "version_cmd": "claude plugin list",
    },
    "context-mode": {
        "kind": "claude-plugin",
        "name": "context-mode@context-mode",
        "version_cmd": "claude plugin list",
    },
    "superpowers": {
        "kind": "claude-plugin",
        "name": "superpowers@superpowers-marketplace",
        "version_cmd": "claude plugin list",
    },
    "stripe": {
        "kind": "claude-plugin",
        "name": "stripe",
        "version_cmd": "claude plugin list",
    },
    "ollama": {"kind": "app", "name": "Ollama", "version_cmd": "ollama --version"},
    "orca": {
        "kind": "app",
        "name": "Orca",
        "version_cmd": "Orca > About (version de la app)",
    },
    "pytest": {
        "kind": "pip",
        "name": "pytest",
        "version_cmd": '"$FRANKENBRAIN_PYTHON" -m pytest --version',
    },
    "black": {
        "kind": "pip",
        "name": "black",
        "version_cmd": '"$FRANKENBRAIN_PYTHON" -m black --version',
    },
    "spec-kit": {
        "kind": "uv-tool",
        "name": "specify-cli",
        "version_cmd": "specify version",
        "git": "https://github.com/github/spec-kit.git",
    },
    "graphifyy": {
        "kind": "uv-tool",
        "name": "graphifyy",
        "version_cmd": "graphify --version",
    },
    "rea": {"kind": "npm", "name": "rea-agents", "version_cmd": "rea-agents --version"},
    "playwright-cli": {
        "kind": "npm",
        "name": "@playwright/cli",
        "version_cmd": "playwright-cli --version",
    },
    "opencode": {
        "kind": "npm",
        "name": "opencode-ai",
        "version_cmd": "opencode --version",
    },
}

BREAKING_RE = re.compile(r"BREAKING|breaking change|^\w+(\(.+\))?!:")
KEYWORD_RE = re.compile(r"bypass|dangerously|skip-permissions|yolo", re.I)
HOOKS_RE = re.compile(
    r"(^|/)(hooks/|\.claude-plugin/|\.codex-plugin/)|(^|/)settings[^/]*\.json$"
)
LICENSE_RE = re.compile(r"^(LICENSE|COPYING)", re.I)
INSTALL_SCRIPT_RE = re.compile(r'^\+.*"((?:pre|post)?install)"\s*:', re.M)
VERSION_RE = re.compile(r"\d+(?:\.\d+)+")
HEX_RE = re.compile(r"[0-9a-f]{7,40}")
SHA_RE = re.compile(r"sha=([0-9a-f]{7,40})")
REPO_RE = re.compile(r"github\.com/([\w.-]+)/([\w.-]+)")


class Pin(NamedTuple):
    raw: str
    version: tuple[int, ...] | None
    sha: str | None
    ref: str


def parse_version(text: str) -> tuple[int, ...] | None:
    match = VERSION_RE.search(text)
    return tuple(int(n) for n in match.group().split(".")) if match else None


def parse_pin(raw: str) -> Pin:
    """Lenient pin parsing: ``v`` prefix, ``rea-agents-6.7.0``, ``2.2.3 (sha=..)``,
    a bare commit (``8b09a9d (2026-08-23)``) and trailing annotations."""
    first = raw.split()[0] if raw.split() else ""
    sha_match = SHA_RE.search(raw)
    if HEX_RE.fullmatch(first) and "." not in first:
        return Pin(raw, None, first, first)
    return Pin(
        raw, parse_version(first), sha_match.group(1) if sha_match else None, first
    )


def fmt_version(version: tuple[int, ...]) -> str:
    return ".".join(str(n) for n in version)


def gh_fetch(path: str) -> tuple[object | None, str | None]:
    """GET ``path`` through ``gh api``; returns ``(data, error)``."""
    if shutil.which("gh") is None:
        return None, "gh no encontrado en PATH"
    try:
        done = subprocess.run(
            ["gh", "api", path],
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT,
            encoding="utf-8",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"gh api fallo: {exc}"[:200]
    if done.returncode != 0:
        return None, (done.stderr.strip() or f"gh exit {done.returncode}")[:200]
    try:
        return json.loads(done.stdout), None
    except ValueError:
        return None, "respuesta de gh no es JSON"


def load_pieces_from_text(text: str) -> list[dict]:
    """Pinned pieces on ``github.com/<owner>/<repo>`` from the manifest text."""
    pieces = []
    for raw in json.loads(text)["pieces"]:
        source = raw.get("source") or {}
        match = REPO_RE.search(source.get("repo") or "")
        pin = source.get("pin")
        if not match or not pin:
            continue
        pieces.append(
            {
                "id": raw["id"],
                "repo": f"{match.group(1)}/{match.group(2)}",
                "pin": pin,
                "skip": raw.get("verdict") == "Skip",
            }
        )
    return pieces


def _resolve_latest(fetch: Fetcher, repo: str, pin: Pin):
    """Return ``({"label","ref","version","sha"}, None)`` or ``(None, error)``."""
    if pin.version is None:
        data, err = fetch(f"repos/{repo}/commits/HEAD")
        sha = data.get("sha") if isinstance(data, dict) else None
        if not sha:
            return None, err or "commits/HEAD sin sha"
        return {"label": sha[:12], "ref": sha, "version": None, "sha": sha}, None
    data, err = fetch(f"repos/{repo}/releases/latest")
    tag = data.get("tag_name") if isinstance(data, dict) else None
    if tag and parse_version(tag):
        return _tag_latest(tag), None
    tags, err2 = fetch(f"repos/{repo}/tags?per_page=100")
    names = [t.get("name", "") for t in tags] if isinstance(tags, list) else []
    parsed = [(parse_version(n), n) for n in names if parse_version(n)]
    if not parsed:
        return None, f"sin release ni tags: {err or ''} | {err2 or 'sin tags'}"[:200]
    version, name = max(parsed, key=lambda p: p[0])
    return _tag_latest(name), None


def _tag_latest(tag: str) -> dict:
    version = parse_version(tag)
    return {"label": fmt_version(version), "ref": tag, "version": version, "sha": None}


def _pin_refs(fetch: Fetcher, repo: str, pin: Pin) -> list[str]:
    """Candidate git refs for the pin, best first."""
    refs = [pin.sha] if pin.sha else []
    if pin.version:
        tags, _ = fetch(f"repos/{repo}/tags?per_page=100")
        if isinstance(tags, list):
            refs += [
                t["name"]
                for t in tags
                if parse_version(t.get("name", "")) == pin.version
            ]
        text = fmt_version(pin.version)
        refs += [pin.ref, f"v{text}", text]
    return list(dict.fromkeys(r for r in refs if r))


def classify(commits: list[dict], files: list[dict], current, latest) -> list[dict]:
    """Deterministic risk flags, each with its evidence string."""
    subjects = [c["commit"]["message"].splitlines()[0] for c in commits]
    names = [f.get("filename", "") for f in files]
    flags: list[dict] = []
    if current and latest and latest[0] > current[0]:
        flags.append(
            {"flag": "major", "evidence": f"major {current[0]} -> {latest[0]}"}
        )
    hits = [s for s in subjects if BREAKING_RE.search(s)]
    if hits:
        flags.append({"flag": "breaking", "evidence": "; ".join(hits[:3])[:300]})
    hooks = [n for n in names if HOOKS_RE.search(n)]
    words = [
        f"{m.group().lower()} en {t}"
        for t in subjects + names
        if (m := KEYWORD_RE.search(t))
    ]
    if hooks or words:
        parts = []
        if hooks:
            parts.append("archivos: " + ", ".join(hooks[:5]))
        if words:
            parts.append("palabra clave: " + "; ".join(words[:3]))
        flags.append({"flag": "hooks-or-permissions", "evidence": " | ".join(parts)})
    pkgs = [f for f in files if f.get("filename", "").split("/")[-1] == "package.json"]
    if pkgs:
        added = [
            m.group(1)
            for f in pkgs
            for m in INSTALL_SCRIPT_RE.finditer(f.get("patch", ""))
        ]
        evidence = (
            f"package.json agrega script {added[0]}"
            if added
            else "package.json changed"
        )
        flags.append({"flag": "install-scripts", "evidence": evidence})
    lic = [n for n in names if LICENSE_RE.match(n.split("/")[-1])]
    if lic:
        flags.append({"flag": "license", "evidence": "archivos: " + ", ".join(lic[:5])})
    return flags


def verdict_for(flags: list[dict]) -> str:
    if any(f["flag"] == "license" for f in flags):
        return "detenida"
    if any(
        f["flag"] == "hooks-or-permissions" and "palabra clave" in f["evidence"]
        for f in flags
    ):
        return "detenida"
    return "revisar" if flags else "lista"


def proposal(piece_id: str, pin: Pin, latest_label: str, repo: str, today: str) -> dict:
    mech = MECHANISMS.get(piece_id)
    folder = f".frankenbrain/backups/upstreams/{today}/{piece_id}/"
    current = fmt_version(pin.version) if pin.version else (pin.sha or pin.raw)
    verify = ["python -m src.local_ci --fast"]
    if mech is None:
        return {
            "mechanism": "manual",
            "update": f"manual: revisar https://github.com/{repo} y actualizar a {latest_label}",
            "backup": f"mkdir -p {folder}  # y copiar a mano lo que se vaya a tocar",
            "rollback": f"manual: volver a {current}",
            "verify": verify,
        }
    kind, name = mech["kind"], mech["name"]
    version_cmd = mech["version_cmd"]
    if kind == "claude-plugin":
        update = f"claude plugin update {name}"
        backup = f"mkdir -p {folder} && claude plugin list > {folder}plugin-list.txt"
        rollback = (
            f"restaurar con {folder}plugin-list.txt y reinstalar {name} en {current}"
        )
        verify = [
            f"{version_cmd}  # {name} {latest_label}",
            *verify,
            "sesion nueva de Claude Code",
        ]
    elif kind == "uv-tool":
        update = f"uv tool upgrade {name}"
        backup = f"mkdir -p {folder} && uv tool list > {folder}uv-tool-list.txt"
        source = (
            f"--from git+{mech['git']}@v{current}"
            if mech.get("git")
            else f"=={current}"
        )
        rollback = (
            f"uv tool install --force {name} {source}"
            if mech.get("git")
            else f"uv tool install --force {name}{source}"
        )
        verify = [version_cmd, *verify]
    elif kind == "pip":
        update = (
            f"editar requirements.txt a {name}=={latest_label} y "
            f'"$FRANKENBRAIN_PYTHON" -m pip install -r requirements.txt'
        )
        backup = f"mkdir -p {folder} && cp requirements.txt {folder}requirements.txt"
        rollback = (
            f"cp {folder}requirements.txt requirements.txt && "
            f'"$FRANKENBRAIN_PYTHON" -m pip install -r requirements.txt'
        )
        verify = [version_cmd, *verify]
    elif kind == "npm":
        update = f"npm i -g {name}@{latest_label}"
        backup = f"mkdir -p {folder} && npm ls -g --depth=0 > {folder}npm-global.txt"
        rollback = f"npm i -g {name}@{current}"
        verify = [version_cmd, *verify]
    else:
        update = (
            f"actualizador de la app {name} (paso del operador) hacia {latest_label}"
        )
        backup = f"mkdir -p {folder} && {version_cmd} > {folder}version.txt"
        rollback = (
            f"reinstalar {name} {current} desde el instalador de la release anterior"
        )
        verify = [version_cmd, *verify]
    return {
        "mechanism": kind,
        "update": update,
        "backup": backup,
        "rollback": rollback,
        "verify": verify,
    }


def _item(fetch: Fetcher, piece: dict, today: str) -> dict:
    pin = parse_pin(piece["pin"])
    item: dict = {
        "id": piece["id"],
        "repo": piece["repo"],
        "pin": piece["pin"],
        "current": fmt_version(pin.version) if pin.version else pin.sha,
        "latest": None,
        "mechanism": MECHANISMS.get(piece["id"], {}).get("kind", "manual"),
        "verdict": None,
        "flags": [],
        "commits": 0,
        "subjects": [],
        "files": [],
        "error": None,
        "proposal": None,
    }
    if piece["skip"]:
        item["verdict"] = "ignorada"
        return item
    if pin.version is None and pin.sha is None:
        item.update(verdict="error", error="pin no interpretable")
        return item
    latest, err = _resolve_latest(fetch, piece["repo"], pin)
    if latest is None:
        item.update(verdict="error", error=err)
        return item
    item["latest"] = latest["label"]
    if pin.version is not None:
        same = latest["version"] <= pin.version
    else:
        same = latest["sha"].startswith(pin.sha) or pin.sha.startswith(latest["sha"])
    if same:
        item["verdict"] = "sin cambios"
        return item
    data, cmp_err = None, None
    for base in _pin_refs(fetch, piece["repo"], pin):
        data, cmp_err = fetch(f"repos/{piece['repo']}/compare/{base}...{latest['ref']}")
        if isinstance(data, dict):
            break
    if not isinstance(data, dict):
        item.update(verdict="error", error=f"compare fallo: {cmp_err}"[:200])
        return item
    commits = data.get("commits") or []
    files = data.get("files") or []
    item["flags"] = classify(commits, files, pin.version, latest["version"])
    item["verdict"] = verdict_for(item["flags"])
    item["commits"] = data.get("total_commits", len(commits))
    item["subjects"] = [c["commit"]["message"].splitlines()[0][:120] for c in commits][
        -MAX_SUBJECTS:
    ]
    item["files"] = [f.get("filename", "") for f in files][:MAX_FILES]
    item["proposal"] = proposal(piece["id"], pin, latest["label"], piece["repo"], today)
    return item


def build_report(pieces: list[dict], fetch: Fetcher, today: str) -> dict:
    cache: dict[str, tuple] = {}

    def cached(path: str):
        if path not in cache:
            cache[path] = fetch(path)
        return cache[path]

    items = []
    for piece in pieces:
        try:
            items.append(_item(cached, piece, today))
        except Exception as exc:  # one item never stops the others
            items.append(
                {
                    "id": piece["id"],
                    "repo": piece["repo"],
                    "pin": piece["pin"],
                    "verdict": "error",
                    "error": f"{type(exc).__name__}: {exc}"[:200],
                    "flags": [],
                    "subjects": [],
                    "files": [],
                    "proposal": None,
                }
            )
    counts = Counter(i["verdict"] for i in items)
    return {
        "date": today,
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "counts": {v: counts[v] for v in VERDICT_ORDER if counts[v]},
        "items": items,
    }


def render_markdown(report: dict) -> str:
    counts = report["counts"]
    summary = ", ".join(f"{v}: {n}" for v, n in counts.items()) or "sin piezas"
    lines = [
        f"# Upstreams {report['date']}",
        "",
        f"Resumen: {summary}",
        "",
        "Nada se aplico; los comandos son una propuesta para el operador.",
        "",
        "| pieza | repo | actual | ultima | veredicto |",
        "|---|---|---|---|---|",
    ]
    for i in report["items"]:
        lines.append(
            f"| {i['id']} | {i['repo']} | {i.get('current') or '-'} "
            f"| {i.get('latest') or '-'} | {i['verdict']} |"
        )
    for i in report["items"]:
        if i["verdict"] == "error":
            lines += ["", f"## {i['id']} (error)", "", f"- {i['error']}"]
        if not i.get("proposal"):
            continue
        p = i["proposal"]
        lines += [
            "",
            f"## {i['id']}: {i['current']} -> {i['latest']} ({i['verdict']})",
            "",
            f"- mecanismo: {p['mechanism']}",
            f"- commits: {i['commits']}, archivos listados: {len(i['files'])}",
        ]
        lines += [f"- flag `{f['flag']}`: {f['evidence']}" for f in i["flags"]]
        lines += [
            "",
            "```",
            f"# actualizar\n{p['update']}",
            f"# backup\n{p['backup']}",
            f"# rollback\n{p['rollback']}",
            "```",
            "",
            "Verificacion:",
        ]
        lines += [f"- [ ] {v}" for v in p["verify"]]
        if i["subjects"]:
            lines += ["", "Cambios:"] + [f"- {s}" for s in i["subjects"]]
    return "\n".join(lines) + "\n"


def render_summary(report: dict) -> str:
    """Short digest: only the pieces that moved or failed, no upstream text."""
    counts = ", ".join(f"{v}: {n}" for v, n in report["counts"].items())
    lines = [
        f"# Upstreams {report['date']}",
        "",
        f"Resumen: {counts or 'sin piezas'}",
        "",
        "| pieza | repo | actual | ultima | veredicto | flags |",
        "|---|---|---|---|---|---|",
    ]
    for i in report["items"]:
        if i["verdict"] in ("sin cambios", "ignorada"):
            continue
        flags = ", ".join(f["flag"] for f in i["flags"]) or "-"
        lines.append(
            f"| {i['id']} | {i['repo']} | {i.get('current') or '-'} "
            f"| {i.get('latest') or '-'} | {i['verdict']} | {flags} |"
        )
    return "\n".join(lines) + "\n"


def all_failed(report: dict) -> bool:
    """True when pieces were checked and every one ended in ``error``."""
    checked = [i for i in report["items"] if i["verdict"] != "ignorada"]
    return bool(checked) and all(i["verdict"] == "error" for i in checked)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prepare upstream update proposals.")
    parser.add_argument("--json", action="store_true", help="Print the JSON report.")
    parser.add_argument("--out", type=Path, default=None, help="Output directory.")
    parser.add_argument("--only", nargs="+", default=None, metavar="ID")
    parser.add_argument("--manifest", type=Path, default=None)
    return parser


def _read_manifest(path: Path | None) -> str:
    if path is not None:
        return path.read_text(encoding="utf-8")
    from src.read_note import read_note
    from src.workspace import resolve_default_vault

    vault, _ = resolve_default_vault()
    return read_note(vault, MANIFEST_NOTE)


def main(
    argv: list[str] | None = None,
    fetch: Fetcher | None = None,
    today: str | None = None,
) -> int:
    args = _build_parser().parse_args(argv)
    try:
        pieces = load_pieces_from_text(_read_manifest(args.manifest))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"manifest ilegible: {exc}", file=sys.stderr)
        return 2
    if args.only:
        pieces = [p for p in pieces if p["id"] in set(args.only)]
    if not pieces:
        print("ninguna pieza que revisar: manifest vacio o --only", file=sys.stderr)
        return 2
    today = today or datetime.now().strftime("%Y-%m-%d")
    report = build_report(pieces, fetch or gh_fetch, today)
    out = args.out or OUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{today}.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (out / f"{today}.md").write_text(render_markdown(report), encoding="utf-8")
    (out / f"{today}-resumen.md").write_text(render_summary(report), encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(
            f"upstreams {today}: "
            + ", ".join(f"{v}: {n}" for v, n in report["counts"].items())
        )
        print(f"informe: {out / (today + '.md')}")
    if all_failed(report):
        print("ningun upstream respondio: revisa `gh auth status`", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
