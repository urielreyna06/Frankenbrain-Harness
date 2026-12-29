"""Tests for native Windows REA provider helper (D003)."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import rea_windows as rw


def _make_fake_tools(tmp_path: Path) -> tuple[Path, Path, Path]:
    tools = tmp_path / "tools"
    ghidra = tools / "ghidra_11.3.1_PUBLIC"
    (ghidra / "support").mkdir(parents=True)
    (ghidra / "support" / "analyzeHeadless.bat").write_text("@echo off\n")
    jadx = tools / "jadx-1.5.1"
    (jadx / "bin").mkdir(parents=True)
    (jadx / "bin" / "jadx.bat").write_text("@echo off\n")
    return tools, ghidra, jadx


def test_discover_providers_finds_installed_and_reports_missing(tmp_path: Path):
    empty = rw.discover_providers(tmp_path / "missing")
    assert not empty.ready
    assert empty.ghidra_dir is None and empty.jadx_dir is None

    tools, ghidra, jadx = _make_fake_tools(tmp_path)
    found = rw.discover_providers(tools)
    assert found.ready
    assert found.ghidra_dir == ghidra.resolve()
    assert found.jadx_dir == jadx.resolve()


def test_upsert_rea_env_inserts_and_updates_idempotently(tmp_path: Path):
    tools, ghidra, jadx = _make_fake_tools(tmp_path)
    providers = rw.discover_providers(tools)
    sample = (
        "[mcp_servers.rea]\n"
        'command = "npx"\n'
        'args = ["-y", "rea-agents@6.7.0", "mcp"]\n\n'
        "[mcp_servers.other]\n"
        'command = "echo"\n'
    )
    first = rw.upsert_rea_env(sample, providers)
    assert "[mcp_servers.rea.env]" in first
    assert f"GHIDRA_INSTALL_DIR = '{ghidra.resolve()}'" in first
    assert f"JADX_HOME = '{jadx.resolve()}'" in first
    assert "[mcp_servers.other]" in first

    # Re-applying replaces in place without duplicating the section.
    second = rw.upsert_rea_env(first, providers)
    assert second.count("[mcp_servers.rea.env]") == 1
    assert "[mcp_servers.other]" in second


def test_upsert_rea_env_rejects_missing_rea_section(tmp_path: Path):
    tools, _, _ = _make_fake_tools(tmp_path)
    providers = rw.discover_providers(tools)
    with pytest.raises(ValueError, match="missing \\[mcp_servers\\.rea\\]"):
        rw.upsert_rea_env('[mcp_servers.other]\ncommand = "echo"\n', providers)


def test_apply_config_creates_backup_and_dry_run_does_not_write(tmp_path: Path):
    tools, _, _ = _make_fake_tools(tmp_path)
    providers = rw.discover_providers(tools)
    cfg = tmp_path / "config.toml"
    original = '[mcp_servers.rea]\ncommand = "npx"\n'
    cfg.write_text(original, encoding="utf-8")

    _, backup_dry = rw.apply_config(cfg, providers, dry_run=True)
    assert backup_dry is None
    assert cfg.read_text(encoding="utf-8") == original

    _, backup = rw.apply_config(cfg, providers, dry_run=False)
    assert backup is not None and backup.is_file()
    assert backup.read_text(encoding="utf-8") == original
    assert "[mcp_servers.rea.env]" in cfg.read_text(encoding="utf-8")


def test_main_exits_2_when_providers_missing_and_0_on_dry_run(tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[mcp_servers.rea]\ncommand = "npx"\n', encoding="utf-8")

    assert rw.main(["--tools-dir", str(tmp_path / "none"), "--config", str(cfg)]) == 2

    tools, _, _ = _make_fake_tools(tmp_path)
    assert rw.main(["--tools-dir", str(tools), "--config", str(cfg)]) == 0
    assert "[mcp_servers.rea.env]" not in cfg.read_text(encoding="utf-8")


def test_upsert_handles_commented_headers_and_rejects_broken_toml(tmp_path: Path):
    tools, _, _ = _make_fake_tools(tmp_path)
    providers = rw.discover_providers(tools)

    commented = (
        "[mcp_servers.rea] # rea server\n"
        'command = "npx"\n\n'
        "[mcp_servers.rea.env] # existing env\n"
        "GHIDRA_INSTALL_DIR = 'C:/old'\n"
    )
    updated = rw.upsert_rea_env(commented, providers)
    assert updated.count("[mcp_servers.rea.env]") == 1

    # Multiline string containing a bracketed line must fail closed instead of
    # writing corrupt TOML.
    multiline = "[mcp_servers.rea]\n" 'note = """\n' "[fake_section]\n" '"""\n'
    with pytest.raises(ValueError, match="generated TOML is invalid"):
        rw.upsert_rea_env(multiline, providers)

    # The real section is already right, but the edit would hit the string. A
    # literal string keeps the result valid TOML with Windows paths too.
    decoy = (
        "note = '''\n[mcp_servers.rea.env]\nold = 1\n[fake_section]\n'''\n"
        "[mcp_servers.rea]\n" + rw.render_env_block(providers)
    )
    with pytest.raises(ValueError, match="changes more than the env"):
        rw.upsert_rea_env(decoy, providers)

    assert "nan" in rw.upsert_rea_env("x = nan\n[mcp_servers.rea]\n", providers)


def test_overrides_require_markers_and_discovery_prefers_newer_numeric_version(
    tmp_path: Path,
):
    empty_g = tmp_path / "empty_ghidra"
    empty_j = tmp_path / "empty_jadx"
    empty_g.mkdir()
    empty_j.mkdir()
    bad = rw.discover_providers(
        tmp_path, ghidra_override=empty_g, jadx_override=empty_j
    )
    assert not bad.ready

    tools = tmp_path / "tools"
    for name in ("ghidra_9.2_PUBLIC", "ghidra_11.3.1_PUBLIC"):
        d = tools / name / "support"
        d.mkdir(parents=True)
        (d / "analyzeHeadless.bat").write_text("@echo off\n")
    jadx = tools / "jadx-1.5.1" / "bin"
    jadx.mkdir(parents=True)
    (jadx / "jadx.bat").write_text("@echo off\n")

    found = rw.discover_providers(tools)
    assert found.ready
    assert found.ghidra_dir is not None
    assert found.ghidra_dir.name == "ghidra_11.3.1_PUBLIC"


def test_render_env_includes_java_home_and_optional_jadx_mcp_jar(tmp_path: Path):
    tools, _, _ = _make_fake_tools(tmp_path)
    fake_jdk = tmp_path / "jdk-23"
    (fake_jdk / "bin").mkdir(parents=True)
    (fake_jdk / "bin" / "java.exe").write_bytes(b"MZ")
    jar = tools / "jadx-headless-mcp-0.7.1.jar"
    jar.write_bytes(b"PK\x03\x04")

    providers = rw.discover_providers(tools, java_home_override=fake_jdk)
    block = rw.render_env_block(providers)
    assert f"JAVA_HOME = '{fake_jdk.resolve()}'" in block
    assert f"REA_JADX_MCP_JAR = '{jar.resolve()}'" in block

    # JDK below 21 or missing bin/java.exe must be rejected.
    old_jdk = tmp_path / "jdk-17"
    (old_jdk / "bin").mkdir(parents=True)
    (old_jdk / "bin" / "java.exe").write_bytes(b"MZ")
    assert not rw._is_valid_java_home(old_jdk)
    assert rw.discover_providers(tools, java_home_override=old_jdk).java_home is None

    empty_jdk = tmp_path / "jdk-23-empty"
    (empty_jdk / "bin").mkdir(parents=True)
    assert not rw._is_valid_java_home(empty_jdk)
    assert rw.discover_providers(tools, java_home_override=empty_jdk).java_home is None

    # CLI flags --java-home and --jadx-mcp-jar work on dry-run.
    cfg = tmp_path / "config.toml"
    cfg.write_text('[mcp_servers.rea]\ncommand = "npx"\n', encoding="utf-8")
    assert (
        rw.main(
            [
                "--tools-dir",
                str(tools),
                "--config",
                str(cfg),
                "--java-home",
                str(fake_jdk),
                "--jadx-mcp-jar",
                str(jar),
            ]
        )
        == 0
    )
