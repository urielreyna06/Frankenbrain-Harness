"""Upstream sync of modified Orca plugins, against real git repositories."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import orca_plugin_sync as ops


def suite(*failures: str) -> tuple[int, str]:
    """Output of a finished Node test run; a failure is ``name`` or ``file|name``."""
    pairs = [name.rpartition("|")[::2] for name in failures]
    lines = [f"✖ {name} (1.5ms)" for _, name in pairs]
    details = "".join(
        f"\ntest at tests/{file or 'a'}.mjs:{line}:1\n✖ {name} (1.5ms)\n  Error\n"
        for line, (file, name) in enumerate(pairs, start=len(pairs))
    )
    summary = f"ℹ pass 3\nℹ fail {len(failures)}\nℹ cancelled 0\nℹ duration_ms 9.5\n"
    end = "Plugin tests failed (node exited with 1).\n" if failures else ""
    return int(bool(failures)), "\n".join([*lines, summary + details + end])


KNOWN = suite("old failure")
LINES = "one\ntwo\nthree\nfour\nfive\n"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(repo: Path, files: dict[str, str], message: str) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)


def init(repo: Path, branch: str) -> None:
    repo.mkdir()
    git(repo, "init", "-q", "-b", branch)
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "core.autocrlf", "false")


def manifest(version: str) -> str:
    return json.dumps({"id": "demo", "version": version})


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """Monorepo upstream at v1.0.0 and a local copy with one change on top."""
    upstream = tmp_path / "upstream"
    init(upstream, "main")
    base = {ops.MANIFEST: manifest("1.0.0"), "app.js": LINES}
    commit(upstream, {f"plugins/demo/{k}": v for k, v in base.items()}, "v1")
    git(upstream, "tag", "v1.0.0")
    parent = tmp_path / "dev"
    parent.mkdir()
    local = parent / "orca-demo"
    init(local, ops.BRANCH)
    commit(local, base, "upstream")
    commit(local, {"app.js": LINES.replace("five", "FIVE")}, "ours")
    git(local, "tag", "-a", "fbk-v1.0.0.1", "-m", "ours")

    calls: list[tuple[str, ...]] = []
    replies = {"test": KNOWN, "validate": (0, ""), "update": (0, "")}

    def orca(*args, env=None):
        calls.append(args)
        reply = replies[args[1]]
        return reply(args) if callable(reply) else reply

    monkeypatch.setattr(ops, "_orca", orca)
    plugin = ops.Plugin("orca-demo", "demo", str(upstream), "plugins/demo")

    def run(installed="1.0.0", dry_run=False):
        return ops.sync(plugin, parent, {"local.demo": installed}, dry_run)

    def release(version, text):
        files = {ops.MANIFEST: manifest(version), "app.js": text}
        commit(upstream, {f"plugins/demo/{k}": v for k, v in files.items()}, version)
        git(upstream, "tag", f"v{version}")

    return SimpleNamespace(
        local=local,
        plugin=plugin,
        upstream=upstream,
        calls=calls,
        replies=replies,
        run=run,
        release=release,
    )


def updates(env) -> list[tuple[str, ...]]:
    return [call for call in env.calls if call[1] == "update"]


def test_up_to_date_does_nothing(setup):
    assert "al día (v1.0.0), versión local fbk-v1.0.0.1" in setup.run()
    assert setup.calls == []


def tags(env) -> list[str]:
    return git(env.local, "tag", "--list", "fbk-v*").splitlines()


def test_our_own_commits_reach_orca_as_the_next_version(setup):
    setup.run()
    commit(setup.local, {"app.js": LINES}, "redesign")
    assert "sin versionar" in setup.run(dry_run=True)
    assert tags(setup) == ["fbk-v1.0.0.1"]
    assert "fbk-v1.0.0.2" in setup.run()
    assert len(updates(setup)) == 1
    commit(setup.local, {"mine.txt": "x"}, "one more, and a release the same day")
    setup.release("1.1.0", LINES.replace("one", "ONE"))
    assert "fbk-v1.1.0.1" in setup.run()
    assert "fbk-v1.0.0.3" in tags(setup)
    assert git(setup.local, "log", "-1", "--format=%s", "fbk-v1.0.0.3").startswith(
        "one"
    )


def test_nothing_is_versioned_until_orca_takes_it(setup):
    commit(setup.local, {"mine.txt": "x"}, "ours")
    setup.replies["update"] = (3, "needs approval")
    with pytest.raises(ops.SyncError, match="needs approval"):
        setup.run()
    assert tags(setup) == ["fbk-v1.0.0.1"]
    setup.release("1.1.0", LINES.replace("one", "ONE"))
    with pytest.raises(ops.SyncError, match="v1.1.0 merged"):
        setup.run()


def test_restore_goes_back_without_losing_history_and_later_releases_still_arrive(
    setup, monkeypatch, capsys
):
    monkeypatch.setattr(ops, "PLUGINS", (setup.plugin,))
    setup.run()
    setup.release("1.1.0", LINES.replace("one", "ONE"))
    setup.run()
    newer = git(setup.local, "rev-parse", "HEAD")
    base = ["--plugins-dir", str(setup.local.parent)]
    assert ops.main([*base, "--restore", "demo", "fbk-v1.0.0.1"]) == 0
    assert "como fbk-v1.0.0.2" in capsys.readouterr().out
    text = (setup.local / "app.js").read_text(encoding="utf-8")
    assert text == LINES.replace("five", "FIVE")
    git(setup.local, "merge-base", "--is-ancestor", newer, "HEAD")
    assert "al día" in setup.run()
    assert ops.main([*base, "--versions"]) == 0
    listed = capsys.readouterr().out
    assert "actual: fbk-v1.0.0.2" in listed and "fbk-v1.1.0.1" in listed
    setup.release("1.2.0", LINES.replace("one", "ONE").replace("three", "THREE"))
    assert "fbk-v1.2.0.1" in setup.run()
    text = (setup.local / "app.js").read_text(encoding="utf-8")
    assert text == "ONE\ntwo\nTHREE\nfour\nFIVE\n"


def test_restore_with_two_releases_of_one_plugin_version_keeps_the_next_whole(setup):
    """Monorepo tags may repeat the plugin version with other files."""
    setup.run()
    files = {f"plugins/demo/{ops.MANIFEST}": manifest("1.0.0")}
    one = LINES.replace("one", "ONE")
    commit(setup.upstream, {**files, "plugins/demo/app.js": one}, "same version")
    git(setup.upstream, "tag", "v1.0.5")
    assert "fbk-v1.0.0.2" in setup.run()
    ops.restore(setup.plugin, setup.local.parent, "fbk-v1.0.0.1")
    ops.restore(setup.plugin, setup.local.parent, "fbk-v1.0.0.3")
    commit(setup.local, {"mine.txt": "x"}, "ours after going back")
    assert "fbk-v1.0.0.4" in setup.run()
    setup.release("1.2.0", one.replace("three", "THREE"))
    setup.run()
    text = (setup.local / "app.js").read_text(encoding="utf-8")
    assert text == "ONE\ntwo\nTHREE\nfour\nFIVE\n"
    assert (setup.local / "mine.txt").exists()


def test_restoring_the_current_version_does_nothing(setup):
    done = ops.restore(setup.plugin, setup.local.parent, "fbk-v1.0.0.1")
    assert "ya está en fbk-v1.0.0.1" in done
    assert setup.calls == [] and tags(setup) == ["fbk-v1.0.0.1"]


@pytest.mark.parametrize("name", ["v1.0.0", "fbk-v9.9.9.9", "HEAD"])
def test_restore_refuses_what_is_not_a_version_of_ours(setup, name):
    setup.run()
    head = git(setup.local, "rev-parse", "HEAD")
    with pytest.raises(ops.SyncError):
        ops.restore(setup.plugin, setup.local.parent, name)
    assert git(setup.local, "rev-parse", "HEAD") == head


def test_two_releases_in_a_row_keep_the_local_change(setup):
    setup.release("1.1.0", LINES.replace("one", "ONE"))
    assert "v1.1.0" in setup.run()
    setup.release("1.2.0", LINES.replace("one", "ONE").replace("two", "TWO"))
    assert "v1.2.0" in setup.run("1.1.0")
    text = (setup.local / "app.js").read_text(encoding="utf-8")
    assert text == "ONE\nTWO\nthree\nfour\nFIVE\n"
    assert updates(setup) == [("plugin", "update", "local.demo")] * 2
    assert len(git(setup.local, "worktree", "list").splitlines()) == 1


def test_conflict_leaves_the_folder_untouched(setup):
    setup.release("1.1.0", LINES.replace("five", "other"))
    head = git(setup.local, "rev-parse", "HEAD")
    with pytest.raises(ops.SyncError, match="conflict.*app.js"):
        setup.run()
    assert git(setup.local, "rev-parse", "HEAD") == head
    assert git(setup.local, "status", "--porcelain") == ""
    assert len(git(setup.local, "worktree", "list").splitlines()) == 1
    assert updates(setup) == []


def test_only_new_test_failures_block(setup):
    setup.release("1.1.0", LINES.replace("one", "ONE"))
    live = str(setup.local)
    setup.replies["test"] = lambda a: (
        KNOWN if a[2] == live else suite("old failure", "new failure")
    )
    with pytest.raises(ops.SyncError, match="breaks tests: tests/a.mjs: new failure"):
        setup.run()
    assert updates(setup) == []


def test_a_suite_that_did_not_run_blocks(setup):
    setup.release("1.1.0", LINES.replace("one", "ONE"))
    setup.replies["test"] = (1, "node not found")
    with pytest.raises(ops.SyncError, match="did not run"):
        setup.run()
    assert updates(setup) == []


def test_more_access_waits_for_the_operator_and_is_retried(setup):
    setup.release("1.1.0", LINES.replace("one", "ONE"))
    setup.replies["update"] = (3, "To approve, run: orca plugin update --approve ap1")
    for _ in range(2):
        with pytest.raises(ops.SyncError, match="needs approval"):
            setup.run()
    assert len(updates(setup)) == 2
    assert "ONE" in (setup.local / "app.js").read_text(encoding="utf-8")
    assert all("--approve" not in call for call in setup.calls)


def test_a_second_failure_with_a_known_name_blocks(setup):
    setup.release("1.1.0", LINES.replace("one", "ONE"))
    live = str(setup.local)
    setup.replies["test"] = lambda a: (
        KNOWN if a[2] == live else suite("old failure", "old failure")
    )
    with pytest.raises(ops.SyncError, match="breaks tests: tests/a.mjs: old failure"):
        setup.run()


def test_the_same_name_failing_in_another_file_blocks(setup):
    setup.release("1.1.0", LINES.replace("one", "ONE"))
    live = str(setup.local)
    setup.replies["test"] = lambda a: suite(
        "a|loads config" if a[2] == live else "b|loads config"
    )
    with pytest.raises(ops.SyncError, match="tests/b.mjs: loads config"):
        setup.run()


def test_a_withdrawn_release_is_forgotten(setup):
    setup.release("1.1.0", LINES.replace("one", "ONE"))
    assert "v1.1.0" in setup.run(dry_run=True)
    git(setup.upstream, "tag", "-d", "v1.1.0")
    assert "fbk-v1.0.0.1" in setup.run()


def test_dirty_folder_is_refused(setup):
    (setup.local / "app.js").write_text("wip", encoding="utf-8")
    with pytest.raises(ops.SyncError, match="uncommitted"):
        setup.run()


def test_prereleases_and_tags_of_other_plugins_are_ignored(setup):
    commit(setup.upstream, {"other.txt": "x"}, "another plugin")
    git(setup.upstream, "tag", "v9.0.0")
    git(setup.upstream, "tag", "v2.0.0-beta.1")
    assert "fbk-v1.0.0.1" in setup.run()


def test_the_plugin_version_wins_over_the_monorepo_tag(setup):
    files = {ops.MANIFEST: manifest("1.1.0"), "app.js": LINES.replace("one", "ONE")}
    commit(setup.upstream, {f"plugins/demo/{k}": v for k, v in files.items()}, "r")
    git(setup.upstream, "tag", "v3.0.0")
    assert "v1.1.0" in setup.run()


def test_dry_run_only_reports(setup):
    setup.release("1.1.0", LINES.replace("one", "ONE"))
    head = git(setup.local, "rev-parse", "HEAD")
    assert "v1.1.0" in setup.run(dry_run=True)
    assert git(setup.local, "rev-parse", "HEAD") == head
    assert setup.calls == []


def test_secrets_do_not_reach_the_plugin_tests(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setenv("DEMO_API_KEY", "x")
    monkeypatch.setattr(ops, "_orca", lambda *a, env=None: seen.update(env) or KNOWN)
    assert ops.failed_tests(tmp_path) == {"tests/a.mjs: old failure": 1}
    assert "DEMO_API_KEY" not in seen
    assert any(name.upper() == "PATH" for name in seen)


@pytest.mark.parametrize("text", ["{broken", json.dumps({"id": "x", "version": "2"})])
def test_a_newest_tag_with_a_bad_manifest_is_reported(setup, text):
    commit(setup.upstream, {f"plugins/demo/{ops.MANIFEST}": text}, "bad")
    git(setup.upstream, "tag", "v2.0.0")
    with pytest.raises(ops.SyncError, match="v2.0.0 has no valid"):
        setup.run()


@pytest.mark.parametrize(
    "reply",
    [
        (1, "ℹ pass 3\ncrash"),
        (1, "✖ old failure (1.5ms)\nℹ pass 3\nrunner crashed"),
        (1, suite()[1]),
        (1, KNOWN[1] + "runner crashed"),
        (1, KNOWN[1].replace("Plugin tests", "runner crashed Plugin tests")),
        (134, KNOWN[1]),
        (1, KNOWN[1].replace("exited with 1", "exited with 134")),
        (1, KNOWN[1].replace("cancelled 0", "cancelled 2")),
        (1, KNOWN[1].replace("fail 1", "fail 2")),
    ],
)
def test_a_suite_that_did_not_finish_blocks(reply, monkeypatch, tmp_path):
    monkeypatch.setattr(ops, "_orca", lambda *a, env=None: reply)
    with pytest.raises(ops.SyncError, match="did not run to the end"):
        ops.failed_tests(tmp_path)


@pytest.mark.parametrize(
    ("reply", "code", "text"),
    [
        ((1, "error: runtime_unavailable"), 0, "no responde"),
        ((1, "unknown command"), 1, "REVISAR"),
        ((0, "not json"), 1, "REVISAR"),
    ],
)
def test_only_a_closed_orca_is_a_quiet_retry(
    reply, code, text, tmp_path, monkeypatch, capsys
):
    (tmp_path / ops.PLUGINS[0].folder).mkdir()
    monkeypatch.setattr(ops, "_orca", lambda *a, env=None: reply)
    monkeypatch.setattr(ops, "sync", lambda *a: pytest.fail("ran"))
    assert ops.main(["--plugins-dir", str(tmp_path)]) == code
    assert text in capsys.readouterr().out


def test_a_machine_without_the_plugins_has_nothing_to_do(tmp_path, monkeypatch):
    monkeypatch.setattr(ops, "_orca", lambda *a, env=None: pytest.fail("ran"))
    assert ops.main(["--plugins-dir", str(tmp_path)]) == 0
