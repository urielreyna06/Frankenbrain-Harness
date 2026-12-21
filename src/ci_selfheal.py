"""Deterministic GitHub issue reporting for a failed local CI run."""

import argparse
import errno
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

from src.learning_capture import redact

REPO_ROOT = Path(__file__).resolve().parent.parent
LOG_LIMIT = 60 * 1024
LABEL = "ci-selfheal"
TIMEOUT = 30
LOCK_WAIT = 60.0
LOCK_POLL = 0.05
CONTENTION_ERRNOS = {
    errno.EACCES,
    errno.EAGAIN,
    getattr(errno, "EWOULDBLOCK", errno.EAGAIN),
    errno.EDEADLK,
}
PATH_PATTERN = re.compile(
    r"(?:FAILED\s+([^\s]+?\.py(?:::[^\s]+)?)|"
    r"would reformat\s+([^\s]+)|"
    r'File\s+"([^"]+)"|'
    r'"path"\s*:\s*"([^"]+)"|'
    r"^[ \t]*(?:[\w-]+[ \t]+FAIL[ \t]+)?"
    r"((?![\\/])[\w.\-/\\]+?\.py)(?=:\d))",
    re.MULTILINE,
)


class CommandError(Exception):
    """A required local command failed without exposing its output."""


def parse_remote(remote: str) -> str:
    value = remote.strip()
    if value.startswith("git@github.com:"):
        path = value.split(":", 1)[1]
    else:
        parsed = urlparse(value)
        if parsed.scheme != "https" or parsed.hostname != "github.com":
            raise ValueError("origin must be a GitHub HTTPS or SSH remote")
        path = parsed.path.lstrip("/")
    path = path.removesuffix(".git").strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", path):
        raise ValueError("origin must identify OWNER/NAME")
    return path


def normalize_error(line: str) -> str:
    value = line.strip().lower().replace("\\", "/")
    value = re.sub(
        r"\b\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}:\d{2}(?:\.\d+)?z?\b", "<time>", value
    )
    value = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "<date>", value)
    value = re.sub(r"\bin\s+\d+(?:\.\d+)?s\b", "", value)
    value = re.sub(r"(?:[a-z]:)?/[^\s]*?(?:temp|tmp)/[^\s]+", "<temp>", value)
    return " ".join(value.split())


def dedupe_key(source: str, error_line: str) -> str:
    payload = f"{source}\n{normalize_error(error_line)}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:12]


def first_error(log: str) -> str:
    lines = [line.strip() for line in log.splitlines() if line.strip()]
    for line in lines:
        if re.search(r"\b(?:FAILED|ERROR|FAIL)\b|would reformat|Traceback", line, re.I):
            return line
    return lines[0] if lines else "CI failed (empty log)"


def shorten_log(log: str) -> str:
    data = log.encode("utf-8")
    if len(data) <= LOG_LIMIT:
        return log
    half = (LOG_LIMIT - 100) // 2
    head = data[:half].decode("utf-8", "ignore")
    tail = data[-half:].decode("utf-8", "ignore")
    return f"{head}\n... [log truncated] ...\n{tail}"


def triage_paths(
    log: str, root: Path = REPO_ROOT
) -> tuple[list[str], list[str], list[str]]:
    policy = json.loads(
        (root / "config" / "hardstop-policy.json").read_text(encoding="utf-8")
    )
    rule = next(
        (item for item in policy["rules"] if item["id"] == "protected-write"), None
    )
    matcher = rule["matcher"] if rule else {"segments": [], "settings": []}
    warnings = [] if rule else ["protected-write rule missing from policy"]
    paths = set()
    protected = set()
    for match in PATH_PATTERN.finditer(log):
        raw = next(group for group in match.groups() if group)
        raw = raw.split("::", 1)[0].replace("\\", "/")
        if raw.startswith("<") and raw.endswith(">"):
            continue
        try:
            candidate = Path(raw)
            if candidate.is_absolute():
                relative = candidate.resolve().relative_to(root.resolve())
            else:
                relative = candidate
                if ".." in relative.parts:
                    continue
            if not (root / relative).resolve().is_relative_to(root.resolve()):
                continue
        except (OSError, ValueError):
            continue
        path = relative.as_posix()
        paths.add(path)
        if (
            set(relative.parts) & set(matcher["segments"])
            or relative.name in matcher["settings"]
        ):
            protected.add(path)
    return sorted(paths), sorted(protected), warnings


def execute(argv: list[str], run) -> str:
    try:
        result = run(
            argv,
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CommandError(f"{argv[0]} unavailable or timed out") from exc
    if result.returncode:
        if (
            argv[:3] == ["gh", "label", "create"]
            and "already exists" in result.stderr.lower()
        ):
            return ""
        raise CommandError(f"{' '.join(argv[:3])} failed (exit {result.returncode})")
    return result.stdout.strip()


def repo_name(explicit: str | None, run) -> str:
    if explicit:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", explicit):
            raise ValueError("--repo must be OWNER/NAME")
        return explicit
    return parse_remote(execute(["git", "remote", "get-url", "origin"], run))


def find_issue(repo: str, key: str, run) -> dict | None:
    output = execute(
        [
            "gh",
            "issue",
            "list",
            "--repo",
            repo,
            "--label",
            LABEL,
            "--state",
            "open",
            "--json",
            "number,title,url,body",
            "--limit",
            "100",
        ],
        run,
    )
    issues = json.loads(output)
    return next(
        (issue for issue in issues if f"Key: {key}" in issue["body"].splitlines()),
        None,
    )


def lock_dir() -> Path:
    base = os.environ.get("FBK_STATE_DIR")
    root = Path(base) if base else Path.home() / ".local" / "state" / "frankenbrain"
    return root / "ci-locks"


def _try_lock(handle) -> bool:
    """Take a non-blocking exclusive lock; False only on contention."""
    try:
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if exc.errno in CONTENTION_ERRNOS:
            return False
        raise CommandError("could not take the report lock") from exc


def _unlock(handle) -> None:
    try:
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass  # closing the handle releases the lock anyway


@contextmanager
def report_lock(repo: str, key: str):
    """Serialize reports for one repo+key across threads and processes."""
    name = hashlib.sha256(f"{repo.lower()}\n{key}".encode("utf-8")).hexdigest()[:32]
    try:
        directory = lock_dir()
        directory.mkdir(parents=True, exist_ok=True)
        handle = open(directory / f"{name}.lock", "a+b")
    except OSError as exc:
        raise CommandError("could not open the report lock") from exc
    try:
        deadline = time.monotonic() + LOCK_WAIT
        while not _try_lock(handle):
            if time.monotonic() >= deadline:
                raise CommandError("another ci-selfheal report holds the lock")
            time.sleep(LOCK_POLL)
        try:
            yield
        finally:
            _unlock(handle)
    finally:
        handle.close()


def body_file(body: str) -> Path:
    path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", suffix=".md", delete=False
        ) as file:
            path = Path(file.name)
            file.write(body)
        return path
    except OSError:
        if path is not None:
            path.unlink(missing_ok=True)
        raise


def report(args, run) -> dict:
    raw_log = args.log_file.read_text(encoding="utf-8-sig", errors="replace")
    redacted_log = redact(raw_log)
    safe_log = shorten_log(redacted_log)
    error = first_error(redacted_log)
    key = dedupe_key(args.source, error)
    paths, protected, warnings = triage_paths(redacted_log, REPO_ROOT)
    repo = repo_name(args.repo, run)
    head = execute(["git", "rev-parse", "--short", "HEAD"], run)
    branch = execute(["git", "branch", "--show-current"], run)
    body = redact(
        f"Key: {key}\nSource: {args.source}\nCommit: {head}\nBranch: {branch}\n"
        f"Paths: {', '.join(paths) or '(none)'}\nProtected: {', '.join(protected) or '(none)'}\n\n"
        f"```text\n{safe_log}\n```\n"
    )
    label_cmd = [
        "gh",
        "label",
        "create",
        LABEL,
        "--repo",
        repo,
        "--color",
        "B60205",
        "--description",
        "CI rota: autorreparacion FBK",
    ]
    list_cmd = [
        "gh",
        "issue",
        "list",
        "--repo",
        repo,
        "--label",
        LABEL,
        "--state",
        "open",
        "--json",
        "number,title,url,body",
        "--limit",
        "100",
    ]
    title = f"[ci-selfheal] {error}"[:80]
    if args.dry_run:
        output = {
            "issue": None,
            "url": None,
            "created": False,
            "key": key,
            "paths": paths,
            "protected": protected,
            "dry_run": True,
            "commands": [
                label_cmd,
                list_cmd,
                [
                    "gh",
                    "issue",
                    "comment",
                    "<existing issue>",
                    "--repo",
                    repo,
                    "--body-file",
                    "<temporary redacted body>",
                ],
                [
                    "gh",
                    "issue",
                    "create",
                    "--repo",
                    repo,
                    "--label",
                    LABEL,
                    "--title",
                    title,
                    "--body-file",
                    "<temporary redacted body>",
                ],
            ],
        }
        if warnings:
            output["warning"] = "; ".join(warnings)
        return output
    execute(label_cmd, run)
    content_path = None
    with report_lock(repo, key):
        existing = find_issue(repo, key, run)
        try:
            content_path = body_file(body)
            if existing:
                execute(
                    [
                        "gh",
                        "issue",
                        "comment",
                        str(existing["number"]),
                        "--repo",
                        repo,
                        "--body-file",
                        str(content_path),
                    ],
                    run,
                )
                number, url, created = existing["number"], existing["url"], False
            else:
                url = execute(
                    [
                        "gh",
                        "issue",
                        "create",
                        "--repo",
                        repo,
                        "--label",
                        LABEL,
                        "--title",
                        title,
                        "--body-file",
                        str(content_path),
                    ],
                    run,
                )
                created = True
                try:
                    number = int(url.rstrip("/").rsplit("/", 1)[-1])
                except ValueError:
                    number = None
                    warnings.append("issue created but number could not be parsed")
        finally:
            if content_path is not None:
                content_path.unlink(missing_ok=True)
    output = {
        "issue": number,
        "url": url,
        "created": created,
        "key": key,
        "paths": paths,
        "protected": protected,
    }
    if warnings:
        output["warning"] = "; ".join(warnings)
    return output


def resolve(args, run) -> dict:
    repo = repo_name(args.repo, run)
    if args.dry_run:
        return {
            "issue": None,
            "dry_run": True,
            "commands": [
                [
                    "gh",
                    "issue",
                    "list",
                    "--repo",
                    repo,
                    "--label",
                    LABEL,
                    "--state",
                    "open",
                    "--json",
                    "number,title,url,body",
                    "--limit",
                    "100",
                ],
                [
                    "gh",
                    "issue",
                    "comment",
                    "<issue>",
                    "--body",
                    f"Resuelto en {args.commit} (CI verde)",
                ],
                ["gh", "issue", "close", "<issue>"],
            ],
        }
    issue = find_issue(repo, args.key, run)
    if not issue:
        return {"issue": None}
    number = issue["number"]
    execute(
        [
            "gh",
            "issue",
            "comment",
            str(number),
            "--repo",
            repo,
            "--body",
            f"Resuelto en {args.commit} (CI verde)",
        ],
        run,
    )
    execute(["gh", "issue", "close", str(number), "--repo", repo], run)
    return {"issue": number, "closed": True}


def main(argv: list[str] | None = None, run=subprocess.run) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("report", "resolve"):
        command = commands.add_parser(name)
        command.add_argument("--repo")
        command.add_argument(
            "--dry-run", action="store_true", default=argparse.SUPPRESS
        )
        if name == "report":
            command.add_argument("--log-file", type=Path, required=True)
            command.add_argument(
                "--source", choices=("stop", "pre-push", "manual"), required=True
            )
        else:
            command.add_argument("--key", required=True)
            command.add_argument("--commit", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "resolve":
            if not re.fullmatch(r"[0-9a-f]{12}", args.key):
                raise ValueError("--key must be 12 lowercase hexadecimal characters")
            if not re.fullmatch(r"[0-9a-fA-F]{7,40}", args.commit):
                raise ValueError("--commit must be 7 to 40 hexadecimal characters")
        output = report(args, run) if args.command == "report" else resolve(args, run)
        code = 0
    except (CommandError, OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        if isinstance(exc, OSError):
            filename = Path(exc.filename).name if exc.filename else "unknown file"
            message = f"{type(exc).__name__}: {filename}"
        else:
            message = str(exc)
        output = {"error": redact(message)}
        code = 2
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    print(json.dumps(output, ensure_ascii=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
