"""D058: unattended allowlist; interactive behaviour is unchanged."""

import os
import subprocess

import pytest

from src.hardstop import decide, load_policy
from pathlib import Path

POLICY = Path(__file__).resolve().parents[1] / "config/hardstop-policy.json"


@pytest.fixture
def lane(tmp_path, monkeypatch):
    root = tmp_path / "lane"
    root.mkdir()
    monkeypatch.setenv("FBK_LANE_ROOT", str(root))
    return root


def run(lane, command, mode="unattended", tool="Bash"):
    return decide(
        tool, {"command": command, "cwd": str(lane)}, load_policy(POLICY), mode
    )


def posix(path):
    return str(path).replace("\\", "/")


def test_git_c_outside_commit_denied(lane, tmp_path):
    other = posix(tmp_path / "otro")
    verdict = run(lane, f"git -C {other} commit -m x")
    assert verdict.action == "deny"
    assert verdict.rule_id == "unattended-allowlist"


@pytest.mark.parametrize(
    "command",
    [
        "python otro_script.py",
        "./mi-binario --x",
        "curl https://example.com",
        "node script.js",
        "git -c core.sshCommand=x fetch",
        "git push origin main",
        "git --git-dir=/x status",
        "python -m http.server",
        "timeout 5 pytest",
        "FOO=1 pytest -q",
        "pytest -q --junitxml=/otro/r.xml",
        "git add /otro/f",
        "cd .. && git commit -m x",
        "ls; rm -- x",
        "find . -delete",
        "git diff --output=x",
        "git branch nueva",
    ],
)
def test_unlisted_commands_denied(lane, command):
    assert run(lane, command).action == "deny"


def test_empty_and_non_string_fail_closed(lane):
    assert run(lane, "").action == "deny"
    assert decide("Bash", {"command": 7}, load_policy(POLICY), "unattended").action == (
        "deny"
    )


@pytest.mark.parametrize(
    "command",
    [
        "python -m src.read_note x",
        "python3 -m src.read_note vault/x.md",
        "pytest -q",
        "pytest tests/ -q -k foo",
        "black --check src tests",
        "python -m pytest -q",
        "git diff --stat",
        "git log --oneline -5",
        "git branch --show-current",
        "git add .",
        "ls -la && cat README.md | head -5",
        "grep -rn foo src",
        "echo hola",
        "cd src && git diff --stat",
    ],
)
def test_allowlisted_commands_allowed(lane, command):
    assert run(lane, command).action == "allow"


def test_git_c_repo_allowed(lane):
    assert run(lane, f"git -C {posix(lane)} add .").action == "allow"
    assert run(lane, f"git -C {posix(lane)} diff --stat").action == "allow"


def test_powershell_probes(lane, tmp_path):
    assert run(lane, "git diff --stat", tool="PowerShell").action == "allow"
    assert run(lane, "Get-Content README.md", tool="PowerShell").action == "allow"
    other = posix(tmp_path / "otro")
    assert run(lane, f"git -C {other} commit -m x", tool="PowerShell").action == (
        "deny"
    )
    assert run(lane, "python otro.py", tool="PowerShell").action == "deny"
    assert run(lane, "Set-Location ..; git commit -m x", tool="PowerShell").action == (
        "deny"
    )
    assert run(lane, "Invoke-WebRequest x", tool="PowerShell").action == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "python otro_script.py",
        "./mi-binario --x",
        "git status",
        "pytest -q",
        "python -m src.read_note x",
        "git add .",
    ],
)
def test_attended_unchanged(lane, command):
    assert run(lane, command, mode="attended").action == "allow"


def test_attended_git_c_outside_unchanged(lane, tmp_path):
    other = posix(tmp_path / "otro")
    assert run(lane, f"git -C {other} commit -m x", mode="attended").action == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "python -m src.key_leases add demo --ttl-hours 1",
        "python -m src.navi_drift --output x",
        "printf -v PATH /outside; pytest -q",
        "printf -v CDPATH /outside; cd dir && git add .",
        "./pytest -q",
        "foo/pytest -q",
        "pytest -p attacker -q",
        "pytest --override-ini=addopts=x -q",
        "pytest -c pytest.ini -q",
        "pytest --confcutdir=. -q",
        "pytest --rootdir=. -q",
        "pytest -o addopts=x -q",
        "git commit -m x",
        "git status",
        "git add --pathspec-from-file=link/list",
    ],
)
def test_unattended_security_regressions(lane, command):
    assert run(lane, command).action == "deny"


def test_symlink_destinations_denied(lane, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    link = lane / "link"
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            capture_output=True,
            text=True,
        )
        if result.returncode:
            pytest.skip(f"directory junction unavailable: {result.stderr}")
    else:
        link.symlink_to(outside, target_is_directory=True)
    assert run(lane, "pytest --junitxml=link/report.xml").action == "deny"
    assert run(lane, "pytest --junitxml link/report.xml").action == "deny"
    assert run(lane, "pytest --basetemp=link/temp").action == "deny"
    assert run(lane, "black link/code.py").action == "deny"
    assert run(lane, "git add link/file").action == "deny"
    assert run(lane, "rm link/file", tool="PowerShell").action == "deny"


def test_missing_or_invalid_lane_root_denies_writers(lane, monkeypatch, tmp_path):
    monkeypatch.delenv("FBK_LANE_ROOT")
    for command in ("pytest -q", "git add .", "python -m black --check src"):
        assert run(lane, command).action == "deny"
    assert run(lane, "ls").action == "allow"
    monkeypatch.setenv("FBK_LANE_ROOT", str(tmp_path / "missing"))
    assert run(lane, "pytest -q").action == "deny"


def test_interactive_security_probes_unchanged(lane):
    for command in (
        "python -m src.key_leases add demo --ttl-hours 1",
        "printf -v PATH /outside",
        "./pytest -q",
        "pytest -p attacker -q",
        "git status",
        "git commit -m x",
    ):
        assert run(lane, command, mode="attended").action == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "./black .",
        r"C:\tmp\python.exe -m pytest",
        r"\\host\share\git.exe add .",
        "./cat x",
        "& 'C:/x/pytest.exe' -q",
    ],
)
def test_unattended_denies_path_qualified_executables_in_powershell(
    lane: Path, command: str
) -> None:
    """B1 (advisor gate r2): PowerShell path-qualified executables must be denied."""
    decision = run(lane, command, tool="PowerShell")
    assert decision.action == "deny", f"expected deny for {command!r}, got {decision}"


@pytest.mark.parametrize(
    "command",
    [
        "tree -o ../out.txt",
        "tree --output=../out.txt",
        "tree -fo ../x",
        "tree -ao x",
        "tree -do ../x",
        "rg --hostname-bin=./x pattern",
        "file -C",
        "file -Cm x",
        "pytest @args.txt",
    ],
)
def test_unattended_denies_tree_output_and_hardening_vectors(
    lane: Path, command: str
) -> None:
    """B2 + hardening (advisor gate r2): tree -o, rg --hostname-bin, file -C, pytest @argfile."""
    decision = run(lane, command)
    assert decision.action == "deny", f"expected deny for {command!r}, got {decision}"
