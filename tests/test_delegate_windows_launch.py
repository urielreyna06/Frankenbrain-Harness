"""D088: delegated CLIs must be spawnable on Windows (npm installs codex.cmd)."""

from __future__ import annotations

import pytest

from src.delegate_dispatch import resolve_launcher

NPM = r"C:\npm\codex.CMD"


def _which(table):
    return lambda name: table.get(name)


def test_posix_argv_is_untouched():
    argv = ["codex", "exec", "-"]
    assert resolve_launcher(argv, windows=False, which=_which({})) == argv


def test_windows_resolves_cmd_shim_to_full_path():
    argv = ["codex", "exec", "-C", r"A:\dev\repo", "-m", "gpt-x", "-"]
    out = resolve_launcher(argv, windows=True, which=_which({"codex": NPM}))
    assert out == [NPM, *argv[1:]]


def test_windows_resolves_exe():
    exe = r"C:\bin\claude.EXE"
    out = resolve_launcher(
        ["claude", "--print"], windows=True, which=_which({"claude": exe})
    )
    assert out == [exe, "--print"]


@pytest.mark.parametrize("cli", ["codex", "agy"])
def test_windows_missing_executable_is_spawn_error(cli):
    with pytest.raises(FileNotFoundError):
        resolve_launcher([cli], windows=True, which=_which({}))


@pytest.mark.parametrize(
    "bad", ["a&b", "50%x", 'q"x', "a|b", "a<b", "a>b", "a^b", "a!b", "a\nb"]
)
def test_windows_cmd_shim_refuses_cmd_metacharacters(bad):
    # cmd.exe re-parses .cmd/.bat arguments (BatBadBut); never pass these through.
    with pytest.raises(OSError):
        resolve_launcher(
            ["codex", "exec", "-C", bad], windows=True, which=_which({"codex": NPM})
        )


def test_main_spawns_through_resolver(monkeypatch):
    import inspect
    import subprocess

    import src.delegate_dispatch as dd

    assert inspect.signature(dd.main).parameters["run"].default is dd.spawn
    seen = []
    monkeypatch.setattr(dd, "resolve_launcher", lambda argv: ["RESOLVED", *argv[1:]])
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: seen.append((cmd, kw)))
    dd.spawn(["codex", "exec"], text=True)
    assert seen[0][0] == ["RESOLVED", "exec"] and seen[0][1]["text"] is True


def test_windows_uses_windows_allowlist_table(tmp_path):
    from src.delegate_dispatch import _validate_config

    allow = str(tmp_path.resolve())
    config = {"allowlist": ["relative/posix"], "windows": {"allowlist": [allow]}}
    assert _validate_config(config, windows=True)[0] == [allow]


def test_posix_ignores_windows_allowlist_table(tmp_path):
    from src.delegate_dispatch import _validate_config

    allow = str(tmp_path.resolve())
    config = {"allowlist": [allow], "windows": {"allowlist": ["relative/win"]}}
    assert _validate_config(config, windows=False)[0] == [allow]


@pytest.mark.parametrize(
    "table", [{"allowlist": ["relative/win"]}, {"allowlist": []}, {"allowlist": "x"}]
)
def test_windows_allowlist_table_fails_closed(tmp_path, table):
    from src.delegate_dispatch import _validate_config

    config = {"allowlist": [str(tmp_path.resolve())], "windows": table}
    with pytest.raises(ValueError):
        _validate_config(config, windows=True)


def test_repo_delegate_policy_is_valid_on_this_os():
    # The tracked policy must load on both Linux and Windows, or the gate is dead.
    import tomllib

    from src.delegate_dispatch import CORE, _validate_config

    with open(CORE / "config/delegate.toml", "rb") as handle:
        allowlist, _ = _validate_config(tomllib.load(handle))
    assert allowlist


def test_spawn_decodes_text_output_as_utf8(monkeypatch):
    # Windows' default text codec is cp1252; CLI output is UTF-8 (byte 0x9d crashed it).
    import subprocess

    import src.delegate_dispatch as dd

    seen = []
    monkeypatch.setattr(dd, "resolve_launcher", lambda argv: argv)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: seen.append(kw))
    dd.spawn(["codex"], text=True)
    dd.spawn(["codex"], capture_output=True)
    assert seen[0]["encoding"] == "utf-8" and seen[0]["errors"] == "replace"
    assert "encoding" not in seen[1]


def test_windows_exe_allows_any_argument():
    exe = r"C:\bin\claude.exe"
    out = resolve_launcher(
        ["claude", "a&b"], windows=True, which=_which({"claude": exe})
    )
    assert out == [exe, "a&b"]
