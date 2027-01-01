"""systemd units for the lanes and the board: gated, quoted and idempotent."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

import pytest

from src import linux_units as lu

ROOT = Path(__file__).resolve().parents[1]
GATED = {"lane-learning", "lane-repair", "harness-sync"}


@pytest.fixture
def calls(tmp_path, monkeypatch):
    recorded: list[list[str]] = []
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(lu.subprocess, "run", lambda argv, **kw: recorded.append(argv))
    return recorded


def test_everything_that_publishes_or_runs_an_agent_is_gated():
    assert {name for name, unit in lu.UNITS.items() if unit.gated} == GATED


def test_lane_schedule_matches_the_windows_registration():
    text = (ROOT / "bin/fbk-lane-register.ps1").read_text(encoding="utf-8")
    learning = re.search(r"'daily (\d\d:\d\d)'", text)[1]
    repair = re.search(r"'default \(Monday (\d\d:\d\d)\)'", text)[1]
    assert lu.UNITS["lane-learning"].calendar == f"*-*-* {learning}:00"
    assert lu.UNITS["lane-repair"].calendar == f"Mon *-*-* {repair}:00"


def test_gated_units_are_written_and_switched_off(tmp_path, calls, capsys):
    """An already enabled timer goes off first, before anything can fail."""
    lu.install(["lane-learning"], dry_run=False, windows_disabled=False)
    assert (tmp_path / "systemd/user/fbk-lane-learning.timer").is_file()
    assert [call[2:] for call in calls] == [["daemon-reload"]]
    assert "sin activar" in capsys.readouterr().out
    calls.clear()
    lu.install(["lane-learning"], dry_run=False, windows_disabled=False)
    assert [call[2:] for call in calls] == [
        ["disable", "--now", "fbk-lane-learning.timer"],
        ["daemon-reload"],
    ]


def test_a_failed_write_leaves_no_held_timer_running(calls, monkeypatch):
    names = ["lane-learning", "lane-repair"]
    lu.install(names, dry_run=False, windows_disabled=True)
    calls.clear()

    def full_disk(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", full_disk)
    with pytest.raises(OSError):
        lu.install(names, dry_run=False, windows_disabled=False)
    timers = [f"fbk-{name}.timer" for name in names]
    assert [call[2:] for call in calls] == [["disable", "--now", *timers]]


def test_operator_confirmation_enables_the_timer(calls):
    lu.install(["lane-repair"], dry_run=False, windows_disabled=True)
    assert calls[-1][2:] == ["enable", "--now", "fbk-lane-repair.timer"]


def test_board_restarts_when_it_dies_and_when_it_hangs(calls):
    lu.install(["esbk-roadmap"], dry_run=False, windows_disabled=False)
    assert [call[2:] for call in calls[1:]] == [
        ["enable", "--now", "fbk-esbk-roadmap.service"],
        ["enable", "--now", "fbk-esbk-roadmap-check.timer"],
    ]
    files = lu.render("esbk-roadmap")
    assert "Restart=on-failure" in files["fbk-esbk-roadmap.service"]
    check = files["fbk-esbk-roadmap-check.service"]
    assert "--max-time 10 http://127.0.0.1:8765/" in check
    assert "|| /usr/bin/systemctl --user restart fbk-esbk-roadmap.service" in check


@pytest.mark.parametrize("bad", ['/srv/a"b', "/srv/a\\b", "/srv/a$b", "/srv/a\nb"])
def test_paths_that_systemd_would_reinterpret_are_rejected(bad):
    with pytest.raises(ValueError):
        lu.render("harness-sync", PurePosixPath(bad))


@pytest.mark.parametrize("name", sorted(lu.UNITS))
def test_units_quote_the_path_and_never_call_the_screen_reader(name):
    service = lu.render(name, Path("/srv/my repo%1"))[f"fbk-{name}.service"]
    assert 'ExecStart="/srv/my repo%%1/bin/fbk" ' in service
    assert "Environment=ORCA_CLI_COMMAND=orca-ide" in service


def test_dry_run_changes_nothing(tmp_path, calls):
    lu.install(sorted(lu.UNITS), dry_run=True, windows_disabled=True)
    assert not calls
    assert not list(tmp_path.iterdir())


def test_publisher_unit_is_hidden_where_the_publisher_is_missing(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/lane_runner.py").write_text("", encoding="utf-8")
    assert set(lu.available(tmp_path)) == {"lane-learning", "lane-repair"}
