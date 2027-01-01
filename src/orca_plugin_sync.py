"""Bring upstream releases into the locally modified Orca plugins.

Each plugin is a git repository next to this checkout whose ``local-fbk`` branch
holds our changes on top of an upstream release. For a newer ``vX.Y.Z`` tag this
merges the release in a throwaway worktree, runs the plugin tests there and only
then fast-forwards the real folder and asks Orca to update it.

It stops without touching the folder or Orca on a dirty folder, a merge conflict,
a test that did not already fail before, or an invalid manifest. It never passes
``--approve``: when a release asks for more access the folder is already merged,
because Orca reads the request from it, but Orca keeps running the old version
until the operator approves. Every state Orca took gets a local tag
``fbk-v<version>.<revision>``; ``--versions`` lists them and ``--restore`` goes back
to one with a new commit, so no history is lost. Exit codes: 0 nothing to do or updated, 1 needs attention.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRANCH = "local-fbk"
MANIFEST = "orca-plugin.json"
TAG_REFS = "refs/upstream-tags"
REVISION = re.compile(r"fbk-v\d+\.\d+\.\d+\.(\d+)")
#: (version in the plugin manifest, version of the upstream tag)
Release = tuple[tuple[int, ...], tuple[int, ...]]
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.IGNORECASE)


@dataclass(frozen=True)
class Plugin:
    folder: str
    plugin_id: str
    url: str
    subdir: str = ""


PLUGINS = (
    Plugin(
        "orca-fleet-flow",
        "fleet-flow",
        "https://github.com/ClayGao/orca-fleet-flow.git",
    ),
    Plugin(
        "orca-activity-monitor",
        "activity-monitor",
        "https://github.com/aamonnaig4/orca-plugins.git",
        "plugins/activity-monitor",
    ),
)


class SyncError(RuntimeError):
    """The plugin needs attention; the installed version was left alone."""


def _run(argv: list[str], *, timeout: int = 600, env: dict[str, str] | None = None):
    return subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def _git(repo: Path, *args: str) -> str:
    done = _run(["git", "-C", str(repo), *args])
    if done.returncode:
        raise SyncError(f"git {args[0]}: {done.stdout.strip()[-600:]}")
    return done.stdout.strip()


def orca_command() -> str:
    """Orca CLI path. Never bare ``orca`` on Linux: that is a screen reader."""
    configured = os.environ.get("ORCA_CLI_COMMAND")
    if configured:
        return configured
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", ""))
        return str(base / "Programs/orca/resources/bin/orca.exe")
    return "orca-ide"


def _orca(*args: str, env: dict[str, str] | None = None) -> tuple[int, str]:
    done = _run([orca_command(), *args], env=env)
    return done.returncode, done.stdout


def installed_versions() -> dict[str, str] | None:
    """``plugin key -> version``, or ``None`` when Orca is not running."""
    code, out = _orca("plugin", "list", "--json")
    if code and "runtime_unavailable" in out:
        return None
    if code:
        raise SyncError(f"orca plugin list failed: {out.strip()[-400:]}")
    try:
        data = json.loads(out)
        data = data.get("result", data) if isinstance(data, dict) else data
        rows = data["plugins"] if isinstance(data, dict) else data
        return {row["pluginKey"]: row["version"] for row in rows}
    except (ValueError, KeyError, TypeError) as exc:
        raise SyncError(f"orca plugin list is unreadable: {exc!r}") from exc


def _version(text: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text)
    return tuple(int(part) for part in match.groups()) if match else None


def releases(repo: Path, plugin: Plugin) -> dict[Release, str]:
    """``(plugin version, tag version) -> tree`` for the stable upstream tags.

    A monorepo tag may carry another number than the plugin inside it, so the
    plugin's own manifest decides and the tag only breaks ties. A newest tag
    without a readable manifest is an error, not a release to skip.
    """
    refspec = f"+refs/tags/v*:{TAG_REFS}/v*"
    _git(repo, "fetch", "--prune", "--no-tags", plugin.url, refspec)
    found: dict[Release, str] = {}
    unreadable = []
    refs = _git(repo, "for-each-ref", "--format=%(refname)", TAG_REFS)
    for ref in refs.splitlines():
        tag = _version(ref.rsplit("/", 1)[1])
        if tag is None:
            continue
        spec = f"{ref}:{plugin.subdir}" if plugin.subdir else f"{ref}^{{tree}}"
        try:
            tree = _git(repo, "rev-parse", "--verify", spec)
            manifest = json.loads(_git(repo, "show", f"{tree}:{MANIFEST}"))
        except (SyncError, ValueError):
            unreadable.append(tag)
            continue
        version = _version(str(manifest.get("version")))
        if manifest.get("id") == plugin.plugin_id and version:
            found[version, tag] = tree
        else:
            unreadable.append(tag)
    if unreadable and max(unreadable) > max((tag for _, tag in found), default=()):
        label = ".".join(map(str, max(unreadable)))
        raise SyncError(f"upstream tag v{label} has no valid plugin manifest")
    return found


def find_base(repo: Path, known: dict[Release, str]) -> tuple[Release, str]:
    """Newest release in our history, and the commit to merge the next one from.

    Releases are recognised by their exact tree. After ``--restore`` the folder is
    on an older release than the newest one seen: that one is not offered again,
    and the next release merges from the one the restored version was built on.
    """
    by_tree = {known[release]: release for release in sorted(known)}

    def hits(revs: str) -> list[tuple[Release, str]]:
        rows = (
            row.split() for row in _git(repo, "log", "--format=%H %T", revs).split("\n")
        )
        return [(by_tree[row[1]], row[0]) for row in rows if row and row[1] in by_tree]

    seen = hits(BRANCH)
    if not seen:
        raise SyncError("no upstream release found in the local history")
    at = BRANCH
    while True:
        log = _git(repo, "log", "--first-parent", "--format=%H %s", at)
        undo = re.search(rf"^(\w+) restore ({REVISION.pattern})$", log, re.MULTILINE)
        held = hits(f"{undo[1]}..{at}" if undo else at)
        if held or not undo:
            return max(seen)[0], max(held or seen)[1]
        at = f"refs/tags/{undo[2]}"


def failed_tests(folder: Path) -> Counter[str]:
    """Failing tests by file and name, with repeats. Raises when the suite did not finish."""
    env = {k: v for k, v in os.environ.items() if not SECRET_NAME.search(k)}
    code, out = _orca("plugin", "test", str(folder), env=env)
    # Node prints this summary once every test ended, then the failure details.
    # Orca closes with Node's exit code: 1 is failed tests, anything else a crash.
    last = out.rstrip().rsplit("\n", 1)[-1]
    summary = dict(
        re.findall(
            r"^(?:ℹ|#)?\s*(pass|fail|cancelled|duration_ms) ([\d.]+)", out, re.MULTILINE
        )
    )
    # Each detail is "test at <file>:<line>:<column>" and then the test name. The
    # position moves between releases, so file and name identify the test.
    details = re.findall(
        r"^test at (.+?):\d+:\d+\s*\n\s*✖ (.+?) \([\d.]+ms\)", out, re.MULTILINE
    )
    failed = Counter(f"{Path(name).as_posix()}: {test}" for name, test in details)
    finished = (
        len(summary) == 4
        and int(summary["pass"]) > 0
        and int(summary["cancelled"]) == 0
        and code == (1 if int(summary["fail"]) else 0)
        and failed.total() >= int(summary["fail"])
        and (not code or last == "Plugin tests failed (node exited with 1).")
    )
    if not finished:
        raise SyncError(f"plugin tests did not run to the end: {out.strip()[-400:]}")
    return failed


def merge_release(repo: Path, tree: str, base: str, label: str) -> str:
    """Merge *tree* into our branch in a temporary worktree; return the commit."""
    release = _git(
        repo, "commit-tree", tree, "-p", base, "-m", f"upstream: release {label}"
    )
    scratch = Path(tempfile.mkdtemp(prefix="fbk-plugin-"))
    work = scratch / repo.name
    try:
        _git(repo, "worktree", "add", "--detach", str(work), BRANCH)
        merge = ["merge", "--no-ff", "-m", f"merge upstream {label}", release]
        done = _run(["git", "-C", str(work), *merge])
        if done.returncode:
            files = _git(work, "diff", "--name-only", "--diff-filter=U")
            raise SyncError(
                f"merge conflict with {label}: {files or done.stdout.strip()[-300:]}"
            )
        new = failed_tests(work) - failed_tests(repo)
        if new:
            raise SyncError(f"{label} breaks tests: {'; '.join(sorted(new))}")
        code, out = _orca("plugin", "validate", str(work))
        if code:
            raise SyncError(f"{label} manifest is invalid: {out.strip()[-400:]}")
        return _git(work, "rev-parse", "HEAD")
    finally:
        _run(["git", "-C", str(repo), "worktree", "remove", "--force", str(work)])
        shutil.rmtree(scratch, ignore_errors=True)


def revision(repo: Path) -> str | None:
    """Our version tag on the current commit, if Orca already took it."""
    tags = _git(repo, "tag", "--points-at", "HEAD", "--list", "fbk-v*").splitlines()
    return next((tag for tag in tags if REVISION.fullmatch(tag)), None)


def manifest_version(repo: Path) -> str:
    return json.loads((repo / MANIFEST).read_text(encoding="utf-8"))["version"]


def install(repo: Path, key: str) -> str:
    """Hand the folder to Orca and tag what it took as our next revision."""
    version = manifest_version(repo)
    code, out = _orca("plugin", "update", key)
    if code == 3:
        raise SyncError(
            f"v{version} merged, Orca needs approval:\n{out.strip()[-1500:]}"
        )
    if code:
        raise SyncError(f"v{version} merged, Orca update failed: {out.strip()[-600:]}")
    tag = revision(repo)
    if tag is None:
        taken = _git(repo, "tag", "--list", f"fbk-v{version}.*").splitlines()
        numbers = [int(m[1]) for m in map(REVISION.fullmatch, taken) if m]
        tag = f"fbk-v{version}.{max(numbers, default=0) + 1}"
        _git(repo, "tag", "-a", tag, "-m", _git(repo, "log", "-1", "--format=%s"))
    return tag


def check_folder(repo: Path) -> None:
    if _git(repo, "branch", "--show-current") != BRANCH:
        raise SyncError(f"the folder is not on branch {BRANCH}")
    if _git(repo, "status", "--porcelain"):
        raise SyncError("the folder has uncommitted changes")


def restore(plugin: Plugin, parent: Path, tag: str) -> str:
    """Bring back the files of *tag* as a new commit and install them.

    An operator's way out, so it does not wait for the plugin tests: Orca already
    ran that version, and a failing test must not block leaving a worse one.
    """
    repo = parent / plugin.folder
    check_folder(repo)
    if not REVISION.fullmatch(tag):
        raise SyncError(f"{tag} is not one of our versions")
    tree = _git(repo, "rev-parse", "--verify", f"refs/tags/{tag}^{{tree}}")
    if tree != _git(repo, "rev-parse", "HEAD^{tree}"):
        back = _git(repo, "commit-tree", tree, "-p", "HEAD", "-m", f"restore {tag}")
        _git(repo, "merge", "--ff-only", back)
    elif current := revision(repo):
        return f"ya está en {current}, no se cambió nada"
    return f"restaurado {tag} como {install(repo, f'local.{plugin.plugin_id}')}"


def sync(plugin: Plugin, parent: Path, installed: dict[str, str], dry_run: bool) -> str:
    """Update one plugin and return a one-line result."""
    repo = parent / plugin.folder
    if not (repo / ".git").exists():
        return "no instalado aquí, se omite"
    check_folder(repo)
    known = releases(repo, plugin)
    base_release, base = find_base(repo, known)
    target = max(known)
    label = "v" + ".".join(map(str, target[0]))
    key = f"local.{plugin.plugin_id}"
    if target > base_release:
        if dry_run:
            return f"hay versión nueva: {label}"
        if revision(repo) is None:
            try:  # our own changes get a version to go back to before the merge
                install(repo, key)
            except SyncError as exc:  # the new release may be what fixes it
                print(f"{plugin.plugin_id}: cambios locales sin versionar: {exc}")
        _git(
            repo, "merge", "--ff-only", merge_release(repo, known[target], base, label)
        )
    version = manifest_version(repo)
    if installed.get(key) == version and target <= base_release:
        if current := revision(repo):
            return f"al día ({label}), versión local {current}"
        if dry_run:
            return f"al día ({label}), con cambios locales sin versionar"
    if dry_run:
        return f"Orca tiene {installed.get(key)}, la carpeta {version}"
    tag = install(repo, key)
    return f"actualizado a {label} con los cambios locales, versión local {tag}"


def _versions(parent: Path, wanted: list[str] | None, dry_run: bool) -> int:
    """List our versions, or go back to the *wanted* ``[plugin, version]``."""
    plugins = {plugin.plugin_id: plugin for plugin in PLUGINS}
    try:
        if wanted:
            if wanted[0] not in plugins:
                raise SyncError(f"unknown plugin {wanted[0]}: {', '.join(plugins)}")
            if dry_run:
                raise SyncError("--restore has no dry run")
            print(restore(plugins[wanted[0]], parent, wanted[1]))
            return 0
        fields = "%(refname:short)  %(creatordate:short)  %(contents:subject)"
        for plugin in PLUGINS:
            repo = parent / plugin.folder
            if (repo / ".git").exists():
                print(
                    f"{plugin.plugin_id} (actual: {revision(repo) or 'sin versionar'})"
                )
                order = ("--sort=-creatordate", "--sort=-version:refname")
                print(
                    _git(repo, "tag", "--list", "fbk-v*", *order, f"--format={fields}")
                )
    except (SyncError, OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"REVISAR: {exc}")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="only report")
    parser.add_argument(
        "--plugins-dir",
        type=Path,
        default=Path(os.environ.get("FBK_ORCA_PLUGINS_DIR") or ROOT.parent),
    )
    only = parser.add_mutually_exclusive_group()
    only.add_argument("--versions", action="store_true", help="list our versions")
    only.add_argument("--restore", nargs=2, metavar=("PLUGIN", "VERSION"))
    args = parser.parse_args(argv)
    if not any((args.plugins_dir / plugin.folder).is_dir() for plugin in PLUGINS):
        print("no hay plugins modificados en este equipo")
        return 0
    if args.versions or args.restore:
        return _versions(args.plugins_dir, args.restore, args.dry_run)
    try:
        installed = installed_versions()
    except (SyncError, OSError, subprocess.SubprocessError) as exc:
        print(f"REVISAR: {exc}")
        return 1
    if installed is None:
        print("Orca no responde: no se cambió nada, se reintenta en la próxima corrida")
        return 0
    failed = 0
    for plugin in PLUGINS:
        try:
            result = sync(plugin, args.plugins_dir, installed, args.dry_run)
        except (SyncError, OSError, subprocess.SubprocessError, ValueError) as exc:
            failed += 1
            result = f"REVISAR: {exc}"
        print(f"{plugin.plugin_id}: {result}")
    return 1 if failed else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
