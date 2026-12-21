"""D088: delegated CLIs must be spawnable on Windows (npm installs codex.cmd)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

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
    resolver = dd.resolve_launcher
    which = Mock(return_value=NPM)
    monkeypatch.setattr(dd.shutil, "which", which)
    monkeypatch.setattr(
        dd, "resolve_launcher", lambda argv, **kw: resolver(argv, windows=True)
    )
    process = SimpleNamespace(
        returncode=0,
        stdin=None,
        stdout=None,
        stderr=None,
        communicate=Mock(return_value=(b"resolved", b"")),
    )
    popen = Mock(return_value=process)
    monkeypatch.setattr(subprocess, "Popen", popen)
    result = dd.spawn(["codex", "exec"], text=True)
    which.assert_any_call("codex")
    assert popen.call_args.args == ([NPM, "exec"],)
    assert popen.call_count == 1
    assert result.stdout == "resolved"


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


def test_delegate_policy_template_is_valid_on_this_os(tmp_path):
    # The versioned template must parse and pass _validate_config on this OS once
    # placeholders are instantiated, without relying on gitignored config/delegate.toml.
    import json
    import tomllib

    from src.delegate_dispatch import CORE, _validate_config

    template_text = (CORE / "config/delegate.example.toml").read_text(encoding="utf-8")
    template_data = tomllib.loads(template_text)
    posix_placeholder = template_data["allowlist"][0]
    win_placeholder = template_data["windows"]["allowlist"][0]

    repo_dir = (tmp_path / "frankenbrain").resolve()
    repo_dir.mkdir()
    instantiated = template_text.replace(
        f'"{posix_placeholder}"', json.dumps(str(repo_dir))
    ).replace(f"'{win_placeholder}'", json.dumps(str(repo_dir)))
    policy_path = tmp_path / "delegate.toml"
    policy_path.write_text(instantiated, encoding="utf-8")

    with open(policy_path, "rb") as handle:
        allowlist, alt_routes = _validate_config(tomllib.load(handle))
    assert allowlist == [str(repo_dir)]
    assert isinstance(alt_routes, list)


def test_repo_delegate_policy_is_valid_on_this_os():
    # Validate the local policy when present; skip explicitly when absent because
    # config/delegate.toml is gitignored in clean clones and worktrees.
    import tomllib

    from src.delegate_dispatch import CORE, _validate_config

    policy_path = CORE / "config/delegate.toml"
    if not policy_path.is_file():
        pytest.skip("config/delegate.toml is gitignored and absent in this checkout")
    with open(policy_path, "rb") as handle:
        allowlist, _ = _validate_config(tomllib.load(handle))
    assert allowlist


def test_spawn_decodes_text_output_as_utf8(monkeypatch):
    # Windows' default text codec is cp1252; CLI output is UTF-8 (byte 0x9d crashed it).
    import subprocess

    import src.delegate_dispatch as dd

    raw = "??\u201d".encode("utf-8") + b"\xff"
    process = SimpleNamespace(
        returncode=0,
        stdin=None,
        stdout=None,
        stderr=None,
        communicate=Mock(return_value=(raw, raw)),
    )
    monkeypatch.setattr(dd, "resolve_launcher", lambda argv, **kw: argv)

    def popen(command, **kwargs):
        kwargs["stdout"].write(raw)
        kwargs["stderr"].write(raw)
        return process

    monkeypatch.setattr(subprocess, "Popen", popen)
    decoded = dd.spawn(["codex"], text=True, capture_output=True)
    binary = dd.spawn(["codex"], capture_output=True)
    assert decoded.stdout == decoded.stderr == "??\u201d\ufffd"
    assert binary.stdout == binary.stderr == raw


def test_windows_exe_allows_any_argument():
    exe = r"C:\bin\claude.exe"
    out = resolve_launcher(
        ["claude", "a&b"], windows=True, which=_which({"claude": exe})
    )
    assert out == [exe, "a&b"]
