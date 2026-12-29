"""Native Windows helper for REA MCP providers (Ghidra / JADX, D003).

Detects local Windows installations of Ghidra and JADX (default under
``%LOCALAPPDATA%\\frankenbrain\\tools``) and prepares or applies a reversible
``[mcp_servers.rea.env]`` block in ``~/.codex/config.toml`` so the REA MCP
process inherits ``GHIDRA_INSTALL_DIR``, ``JADX_HOME`` and their ``bin``
directories on Windows without WSL2.

Safe by default: ``--apply`` is required to write; before any write it validates
the resulting TOML with ``tomllib``, creates a timestamped backup next to the
target config, and refuses if either provider directory lacks its executable
markers (fail closed). Pure stdlib.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SECTION_HEADER = "[mcp_servers.rea.env]"
REA_SECTION_RE = re.compile(r"(?m)^[ \t]*\[mcp_servers\.rea\][ \t]*(?:#[^\r\n]*)?$")
REA_ENV_SECTION_RE = re.compile(
    r"(?m)^[ \t]*\[mcp_servers\.rea\.env\][ \t]*(?:#[^\r\n]*)?$"
)
NEXT_SECTION_RE = re.compile(r"(?m)^[ \t]*\[[^\]]+\][ \t]*(?:#[^\r\n]*)?$")


@dataclass(frozen=True)
class ProviderPaths:
    ghidra_dir: Path | None
    jadx_dir: Path | None
    java_home: Path | None = None
    jadx_mcp_jar: Path | None = None

    @property
    def ready(self) -> bool:
        return self.ghidra_dir is not None and self.jadx_dir is not None


def default_tools_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "frankenbrain" / "tools"
    return Path.home() / ".local" / "share" / "frankenbrain" / "tools"


def _version_sort_key(path: Path) -> tuple[tuple[int, ...], str]:
    nums = tuple(int(part) for part in re.findall(r"\d+", path.name))
    return (nums, path.name.lower())


def _is_valid_ghidra_dir(path: Path) -> bool:
    return path.is_dir() and (
        (path / "support" / "analyzeHeadless.bat").is_file()
        or (path / "ghidraRun.bat").is_file()
    )


def _is_valid_jadx_dir(path: Path) -> bool:
    return path.is_dir() and (
        (path / "bin" / "jadx.bat").is_file() or (path / "bin" / "jadx").is_file()
    )


def _find_ghidra(tools_dir: Path) -> Path | None:
    if not tools_dir.is_dir():
        return None
    candidates = [
        child
        for child in tools_dir.iterdir()
        if child.name.lower().startswith("ghidra") and _is_valid_ghidra_dir(child)
    ]
    if not candidates:
        return None
    candidates.sort(key=_version_sort_key, reverse=True)
    return candidates[0].resolve()


def _find_jadx(tools_dir: Path) -> Path | None:
    if not tools_dir.is_dir():
        return None
    candidates = [
        child
        for child in tools_dir.iterdir()
        if child.name.lower().startswith("jadx") and _is_valid_jadx_dir(child)
    ]
    if not candidates:
        return None
    candidates.sort(key=_version_sort_key, reverse=True)
    return candidates[0].resolve()


MIN_JDK_MAJOR = 21


def _jdk_major_version(path: Path) -> int | None:
    release = path / "release"
    if release.is_file():
        try:
            text = release.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            text = ""
        m = re.search(r'JAVA_VERSION="(\d+)(?:\.(\d+))?', text)
        if m:
            major = int(m.group(1))
            if major == 1 and m.group(2):
                return int(m.group(2))
            return major
    m = re.search(r"(?:^|[^0-9])(\d+)", path.name)
    return int(m.group(1)) if m else None


def _is_valid_java_home(path: Path, min_major: int = MIN_JDK_MAJOR) -> bool:
    if not path.is_dir():
        return False
    has_java = (path / "bin" / "java.exe").is_file() or (
        path / "bin" / "java"
    ).is_file()
    if not has_java:
        return False
    major = _jdk_major_version(path)
    return major is not None and major >= min_major


def _find_java_home() -> Path | None:
    env_home = os.environ.get("JAVA_HOME", "").strip()
    if env_home:
        p = Path(env_home)
        if _is_valid_java_home(p):
            return p.resolve()
    java_root = Path(r"C:\Program Files\Java")
    if java_root.is_dir():
        candidates = [
            child
            for child in java_root.iterdir()
            if child.name.lower().startswith("jdk") and _is_valid_java_home(child)
        ]
        if candidates:
            candidates.sort(key=_version_sort_key, reverse=True)
            return candidates[0].resolve()
    return None


def _find_jadx_mcp_jar(tools_dir: Path) -> Path | None:
    if not tools_dir.is_dir():
        return None
    candidates = [p for p in tools_dir.rglob("jadx-headless-mcp*.jar") if p.is_file()]
    if not candidates:
        return None
    candidates.sort(key=_version_sort_key, reverse=True)
    return candidates[0].resolve()


def discover_providers(
    tools_dir: Path,
    *,
    ghidra_override: Path | None = None,
    jadx_override: Path | None = None,
    java_home_override: Path | None = None,
    jadx_mcp_jar_override: Path | None = None,
) -> ProviderPaths:
    """Locate Ghidra and JADX installations under *tools_dir* or explicit overrides.

    Explicit overrides must still contain the real provider executable markers.
    """
    ghidra = None
    if ghidra_override is not None:
        if _is_valid_ghidra_dir(ghidra_override):
            ghidra = ghidra_override.resolve()
    else:
        ghidra = _find_ghidra(tools_dir)

    jadx = None
    if jadx_override is not None:
        if _is_valid_jadx_dir(jadx_override):
            jadx = jadx_override.resolve()
    else:
        jadx = _find_jadx(tools_dir)

    java_home = (
        java_home_override.resolve()
        if (java_home_override is not None and _is_valid_java_home(java_home_override))
        else (None if java_home_override is not None else _find_java_home())
    )
    jadx_mcp_jar = (
        jadx_mcp_jar_override.resolve()
        if (jadx_mcp_jar_override is not None and jadx_mcp_jar_override.is_file())
        else _find_jadx_mcp_jar(tools_dir)
    )

    return ProviderPaths(
        ghidra_dir=ghidra,
        jadx_dir=jadx,
        java_home=java_home,
        jadx_mcp_jar=jadx_mcp_jar,
    )


def _toml_literal(value: str) -> str:
    """Encode a Windows path as a TOML single-quoted literal string."""
    if "'" in value or "\n" in value or "\r" in value:
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return f"'{value}'"


def render_env_block(providers: ProviderPaths) -> str:
    """Render the ``[mcp_servers.rea.env]`` TOML block for *providers*."""
    if not providers.ready:
        raise ValueError("both ghidra_dir and jadx_dir must exist before rendering env")
    assert providers.ghidra_dir is not None and providers.jadx_dir is not None
    jadx_bin = providers.jadx_dir / "bin"
    ghidra_support = providers.ghidra_dir / "support"
    lines = [
        SECTION_HEADER,
        f"GHIDRA_INSTALL_DIR = {_toml_literal(str(providers.ghidra_dir))}",
        f"JADX_HOME = {_toml_literal(str(providers.jadx_dir))}",
        f"REA_EXTRA_PATH = {_toml_literal(f'{jadx_bin};{ghidra_support}')}",
    ]
    if providers.java_home is not None:
        lines.append(f"JAVA_HOME = {_toml_literal(str(providers.java_home))}")
    if providers.jadx_mcp_jar is not None:
        lines.append(f"REA_JADX_MCP_JAR = {_toml_literal(str(providers.jadx_mcp_jar))}")
    return "\n".join(lines) + "\n"


def upsert_rea_env(toml_text: str, providers: ProviderPaths) -> str:
    """Insert or replace ``[mcp_servers.rea.env]`` inside *toml_text* and validate TOML."""
    if not REA_SECTION_RE.search(toml_text):
        raise ValueError("config is missing [mcp_servers.rea] section")
    block = render_env_block(providers)
    match = REA_ENV_SECTION_RE.search(toml_text)
    if match:
        next_match = NEXT_SECTION_RE.search(toml_text, match.end())
        end = next_match.start() if next_match else len(toml_text)
        prefix = toml_text[: match.start()]
        suffix = toml_text[end:]
        sep = "\n" if suffix and not block.endswith("\n\n") else ""
        updated = prefix + block + sep + suffix
    else:
        rea_match = REA_SECTION_RE.search(toml_text)
        assert rea_match is not None
        next_match = NEXT_SECTION_RE.search(toml_text, rea_match.end())
        insert_at = next_match.start() if next_match else len(toml_text)
        prefix = toml_text[:insert_at]
        if prefix and not prefix.endswith("\n\n"):
            prefix = prefix.rstrip("\n") + "\n\n"
        suffix = toml_text[insert_at:]
        sep = "\n" if suffix else ""
        updated = prefix + block + sep + suffix

    try:
        # Floats stay text: nan is never equal to itself.
        expected = tomllib.loads(toml_text, parse_float=str)
        parsed = tomllib.loads(updated, parse_float=str)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"generated TOML is invalid: {exc}") from exc
    # Text matching can land inside a multiline string and still parse, so the
    # result must equal the original with only the env section changed.
    new_env = tomllib.loads(block)["mcp_servers"]["rea"]["env"]
    rea = expected.get("mcp_servers", {}).get("rea")
    if isinstance(rea, dict):
        rea["env"] = new_env
    if rea is None or parsed != expected:
        raise ValueError("generated TOML is invalid: it changes more than the env")
    return updated


def apply_config(
    config_path: Path,
    providers: ProviderPaths,
    *,
    dry_run: bool = True,
) -> tuple[str, Path | None]:
    """Preview or apply the updated TOML config with a timestamped backup."""
    original = config_path.read_text(encoding="utf-8")
    updated = upsert_rea_env(original, providers)
    if dry_run:
        return updated, None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = config_path.with_name(f"{config_path.name}.bak-d003-{stamp}")
    shutil.copy2(config_path, backup)
    config_path.write_text(updated, encoding="utf-8")
    return updated, backup


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect or inject native Windows Ghidra/JADX paths for REA MCP (D003)."
    )
    parser.add_argument("--tools-dir", type=Path, default=default_tools_dir())
    parser.add_argument("--ghidra-dir", type=Path, default=None)
    parser.add_argument("--jadx-dir", type=Path, default=None)
    parser.add_argument("--java-home", type=Path, default=None)
    parser.add_argument("--jadx-mcp-jar", type=Path, default=None)
    parser.add_argument(
        "--config",
        type=Path,
        default=Path.home() / ".codex" / "config.toml",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Back up --config and write [mcp_servers.rea.env] (default is dry-run).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    providers = discover_providers(
        args.tools_dir,
        ghidra_override=args.ghidra_dir,
        jadx_override=args.jadx_dir,
        java_home_override=args.java_home,
        jadx_mcp_jar_override=args.jadx_mcp_jar,
    )
    print(f"ghidra_dir={providers.ghidra_dir or 'MISSING'}")
    print(f"jadx_dir={providers.jadx_dir or 'MISSING'}")
    if not providers.ready:
        print(
            "D003: Ghidra/JADX not installed yet under "
            f"{args.tools_dir}; run bin/fbk-rea-windows-setup.ps1 first."
        )
        return 2

    if not args.config.is_file():
        print(f"D003: config not found: {args.config}", file=sys.stderr)
        return 1

    try:
        _, backup = apply_config(args.config, providers, dry_run=not args.apply)
    except (ValueError, OSError) as exc:
        print(f"D003: failed to update config: {exc}", file=sys.stderr)
        return 1

    if args.apply:
        print(f"Updated {args.config} (backup: {backup})")
    else:
        print(f"DRY-RUN OK for {args.config}:")
        print(render_env_block(providers).rstrip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
