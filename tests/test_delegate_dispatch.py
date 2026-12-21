"""B21 delegation preference gate: blocks instead of silently doing direct work."""

from __future__ import annotations

import pytest

from src.delegate_dispatch import DelegationTask, preference_gate, select_model_tier
from tests.fixtures_delegate import make_repos


def test_model_tier_selects_light_for_clear_small_read_only_task():
    decision = select_model_tier("Fix a typo in the README", file_count=1)

    assert decision.tier == "light"
    assert decision.confidence >= 0.80
    assert not decision.escalated
    assert decision.reason


def test_model_tier_selects_medium_for_scoped_feature():
    decision = select_model_tier("Add a focused unit test for the parser", file_count=2)

    assert decision.tier == "medium"
    assert decision.confidence >= 0.75
    assert not decision.escalated
    assert decision.reason


def test_model_tier_escalates_security_sensitive_task():
    decision = select_model_tier(
        "Update the login validation", is_security_sensitive=True
    )

    assert decision.tier == "heavy"
    assert decision.escalated
    assert "security" in decision.reason


@pytest.mark.parametrize(
    "prompt,file_count,reason",
    [
        ("Plan a new architecture across services", 4, "architecture"),
        ("Migrate the database schema", 2, "migration"),
    ],
)
def test_model_tier_escalates_complex_work(prompt, file_count, reason):
    decision = select_model_tier(prompt, file_count=file_count)

    assert decision.tier == "heavy"
    assert decision.escalated
    assert reason in decision.reason


@pytest.mark.parametrize("prompt", ["", "arregla esto"])
def test_model_tier_escalates_vague_prompt_with_low_confidence(prompt):
    decision = select_model_tier(prompt)

    assert decision.tier == "heavy"
    assert decision.confidence < 0.70
    assert decision.escalated
    assert "confidence" in decision.reason


def test_model_tier_escalates_when_confidence_falls_below_custom_threshold():
    decision = select_model_tier("Fix a typo in the README", confidence_threshold=0.95)

    assert decision.tier == "heavy"
    assert decision.confidence == 0.90
    assert decision.escalated
    assert "low confidence" in decision.reason


@pytest.mark.parametrize("threshold", [0, -0.01, 1.01, float("nan")])
def test_model_tier_rejects_invalid_confidence_threshold(threshold):
    with pytest.raises(ValueError, match="confidence_threshold"):
        select_model_tier("Fix a typo", confidence_threshold=threshold)


def _task(repo, cwd=None, **kw):
    kw.setdefault("route", "cli")
    kw.setdefault("prompt", "do it")
    return DelegationTask(
        task_id="t1",
        repo=str(repo),
        cwd=str(cwd or repo),
        agent="codex",
        **kw,
    )


def test_delegate_preference_blocks_instead_of_direct_work(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    d = preference_gate(
        _task(repo_a), allowlist=[str(repo_a)], executor_available=False
    )
    assert d.status == "blocked"
    assert d.reason == "no_executor_available"


def test_direct_fallback_requires_recorded_authorization(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    for kw in (
        {"allow_direct": True},
        {"allow_direct": True, "allow_direct_reason": ""},
    ):
        d = preference_gate(
            _task(repo_a, **kw), allowlist=[str(repo_a)], executor_available=False
        )
        assert d.status == "blocked"
        assert d.reason == "direct_without_recorded_authorization"


def test_direct_with_authorization_is_recorded(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    t = _task(repo_a, allow_direct=True, allow_direct_reason="user approved")
    d = preference_gate(t, allowlist=[str(repo_a)], executor_available=False)
    assert d.status == "direct"
    assert "user approved" in d.record.reason


def test_scope_violation_blocks_before_preference(tmp_path):
    repo_a, _, external = make_repos(tmp_path)
    d = preference_gate(
        _task(external), allowlist=[str(repo_a)], executor_available=True
    )
    assert d.status == "blocked"
    assert d.reason == "repo_not_allowed"


@pytest.mark.parametrize("available", [True, False])
@pytest.mark.parametrize("prefer", [True, False])
@pytest.mark.parametrize("scoped", [True, False])
def test_every_decision_has_record(tmp_path, available, prefer, scoped):
    repo_a, _, external = make_repos(tmp_path)
    repo = repo_a if scoped else external
    d = preference_gate(
        _task(repo, prefer_delegate=prefer),
        allowlist=[str(repo_a)],
        executor_available=available,
    )
    r = d.record
    assert (r.agent, r.route, r.task_id, r.attempt) == ("codex", "cli", "t1", 0)
    assert r.repo == str(repo) and r.cwd == str(repo)
    assert r.allowlist == [str(repo_a)]
    assert r.reason == d.reason
    assert d.status in ("dispatch", "blocked", "direct")


# --- dispatcher --------------------------------------------------------------

import json  # noqa: E402
from pathlib import Path  # noqa: E402

from src.delegate_budget import Budget  # noqa: E402
from src.delegate_dispatch import build_command, dispatch  # noqa: E402
from src.delegate_fallback import FallbackPolicy  # noqa: E402
from tests.fixtures_delegate import make_fake_run  # noqa: E402

GOOD_DOC = "---\ntype: spec\ntitle: T\ntags: [a]\n---\nbody src/a.py:3\n"


class _Out:
    """Fake run returning fixed stdout, to exercise validation."""

    def __init__(self, text):
        self.calls = 0
        self.text = text

    def __call__(self, command, **kw):
        import subprocess

        self.calls += 1
        return subprocess.CompletedProcess(
            command, 0, json.dumps({"result": self.text}), ""
        )


def _go(tmp_path, mode, *, route="claude:haiku", policy=None, cwd="ok", **kw):
    repo_a, _, _ = make_repos(tmp_path)
    run = make_fake_run(mode)
    task = _task(repo_a, cwd=repo_a / "nope" if cwd == "bad" else None)
    task = DelegationTask(**{**task.__dict__, "route": route})
    log = tmp_path / "log.jsonl"
    res = dispatch(
        task,
        allowlist=[str(repo_a)],
        run=run,
        policy=policy or FallbackPolicy(),
        budget=Budget(limit=10_000),
        log_path=log,
        **kw,
    )
    return res, run, log


CASES = [
    # mode, kwargs, status, attempts, calls
    ("ok", {}, "ok", 1, 1),
    ("ok", {"cwd": "bad"}, "blocked", 1, 0),
    ("trust_denied", {}, "failed", 1, 1),
    ("429", {}, "failed", 1, 1),
    (
        "429",
        {"policy": FallbackPolicy(alt_routes=("claude:sonnet",))},
        "failed",
        2,
        2,
    ),
    ("timeout", {}, "failed", 2, 2),
    ("malformed_json", {}, "failed", 1, 1),
]


@pytest.mark.parametrize("mode,kw,status,attempts,calls", CASES)
def test_dispatch_modes(tmp_path, mode, kw, status, attempts, calls):
    res, run, log = _go(tmp_path, mode, **kw)
    assert (res.status, res.attempts, run.calls) == (status, attempts, calls)
    if mode == "429" and kw:
        assert [r.route for r in res.records] == ["claude:haiku", "claude:sonnet"]


def test_timeout_cap_and_reason(tmp_path):
    res, run, _ = _go(tmp_path, "timeout", policy=FallbackPolicy(max_attempts=3))
    assert run.calls == 3 and res.records[-1].exit_status == "timeout"


@pytest.mark.parametrize(
    "kwargs,expected",
    [
        ({}, 600),
        ({"timeout_s": 45}, 45),
        ({"startup_timeout_s": 30}, 30),
        ({"timeout_s": 45, "startup_timeout_s": 30}, 45),
    ],
)
def test_dispatch_total_timeout_and_legacy_alias(tmp_path, kwargs, expected):
    repo, _, _ = make_repos(tmp_path)
    seen = []

    def run(command, **options):
        import subprocess

        seen.append(options["timeout"])
        return subprocess.CompletedProcess(
            command, 0, json.dumps({"result": "answer"}), ""
        )

    result = dispatch(
        _task(repo, route="claude:haiku"),
        allowlist=[str(repo)],
        run=run,
        budget=Budget(limit=10_000),
        log_path=tmp_path / "log.jsonl",
        **kwargs,
    )
    assert result.status == "ok"
    assert seen == [expected]


@pytest.mark.parametrize(
    "text,kw",
    [
        ("no frontmatter", {}),
        ("---\nkind: spec\ntitle: T\n---\nx\n", {}),
        (GOOD_DOC.replace(" src/a.py:3", ""), {"require_citations": True}),
    ],
)
def test_no_go_persists_nothing(tmp_path, text, kw):
    repo_a, _, _ = make_repos(tmp_path)
    dest = repo_a / "out.md"
    res = dispatch(
        _task(repo_a, route="claude:haiku"),
        allowlist=[str(repo_a)],
        run=_Out(text),
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
        doc_type="spec",
        dest=dest,
        **kw,
    )
    assert res.status == "no_go" and not dest.exists()


def test_valid_output_persisted(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    dest = repo_a / "out.md"
    res = dispatch(
        _task(repo_a, route="claude:haiku"),
        allowlist=[str(repo_a)],
        run=_Out(GOOD_DOC),
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
        doc_type="spec",
        dest=dest,
        require_citations=True,
    )
    assert res.status == "ok" and dest.read_text() == GOOD_DOC


def test_budget_exceeded_before_launch_zero_calls(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    run = make_fake_run("ok")
    res = dispatch(
        _task(repo_a, route="claude:haiku"),
        allowlist=[str(repo_a)],
        run=run,
        budget=Budget(limit=1),
        log_path=tmp_path / "l.jsonl",
    )
    assert res.status == "budget_exceeded" and run.calls == 0


def test_every_attempt_logged_jsonl(tmp_path):
    res, _, log = _go(tmp_path, "timeout")
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    assert len(lines) == res.attempts == 2
    assert [x["attempt"] for x in lines] == [1, 2]
    assert all(x["tokens_estimated"] is True and x["tokens"] > 0 for x in lines)


def test_opencode_command_uses_dir_and_variant(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    t = _task(repo_a, route="opencode:opencode-go/deepseek-v4-pro:medium")
    cmd = build_command(t, repo_a)
    assert cmd == [
        "opencode", "run", "-m", "opencode-go/deepseek-v4-pro", "--variant",
        "medium", "--dir", str(repo_a), "--format", "json", "--", "do it",
    ]  # fmt: skip
    c = build_command(_task(repo_a, route="claude:haiku"), repo_a)
    assert c == ["claude", "--model", "haiku", "--print", "--output-format",
                 "json"]  # fmt: skip


def _capture_run():
    seen = []

    def run(command, **kw):
        import subprocess

        seen.append((command, kw))
        return subprocess.CompletedProcess(command, 0, '{"result":"ok"}', "")

    run.seen = seen
    return run


@pytest.mark.usefixtures("require_symlinks")
def test_opencode_dir_is_resolved_cwd_for_symlinked_cwd(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(repo_a, target_is_directory=True)
    run = _capture_run()
    res = dispatch(
        _task(link, route="opencode:m:high"),
        allowlist=[str(repo_a)],
        run=run,
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
    )
    cmd = run.seen[0][0]
    assert res.status == "ok"
    assert cmd[cmd.index("--dir") + 1] == str(repo_a.resolve())


def test_claude_prompt_goes_via_stdin_not_argv(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    run = _capture_run()
    dispatch(
        _task(repo_a, route="claude:haiku", prompt="--dangerous x"),
        allowlist=[str(repo_a)],
        run=run,
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
    )
    cmd, kw = run.seen[0]
    assert "--dangerous x" not in cmd and kw["input"] == "--dangerous x"


def test_opencode_prompt_after_double_dash(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    cmd = build_command(_task(repo_a, route="opencode:m", prompt="--x"), repo_a)
    assert cmd[-2:] == ["--", "--x"]


def test_spawn_oserror_logged_and_failed(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)

    def boom(command, **kw):
        raise FileNotFoundError("claude")

    log = tmp_path / "l.jsonl"
    res = dispatch(
        _task(repo_a, route="claude:haiku"),
        allowlist=[str(repo_a)],
        run=boom,
        budget=Budget(limit=10_000),
        log_path=log,
    )
    assert (res.status, res.reason) == ("failed", "spawn_error")
    assert json.loads(log.read_text().splitlines()[-1])["reason"] == "spawn_error"


def test_attempt_cap_is_explicit_guard_not_assert(tmp_path):
    res, run, _ = _go(tmp_path, "ok", policy=FallbackPolicy(max_attempts=0))
    assert (res.status, res.reason) == ("failed", "attempt_cap_reached")
    assert run.calls == 0


def test_budget_exceeded_appends_record(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    log = tmp_path / "l.jsonl"
    res = dispatch(
        _task(repo_a, route="claude:haiku"),
        allowlist=[str(repo_a)],
        run=make_fake_run("ok"),
        budget=Budget(limit=1),
        log_path=log,
    )
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    assert res.status == "budget_exceeded" and len(res.records) == 1
    assert len(lines) == 1 and lines[0]["reason"] == "budget_exceeded_before_launch"


def test_workload_run_cwd_param_defaults_to_root():
    import subprocess

    from src import workload_run

    seen = []

    def fake(command, **kw):
        seen.append(kw["cwd"])
        return subprocess.CompletedProcess(command, 0, "", "")

    workload_run._verify(["x"], fake, 1)
    workload_run._verify(["x"], fake, 1, cwd=Path("/tmp"))
    assert seen == [workload_run.ROOT, Path("/tmp")]


# --- B22: codex route, claude effort ---------------------------------------


def test_codex_command_with_effort(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    cmd = build_command(_task(repo_a, route="codex:gpt-5.5:high"), repo_a)
    assert cmd == [
        "codex", "exec", "--sandbox", "workspace-write", "-C", str(repo_a),
        "-m", "gpt-5.5", "-c", "model_reasoning_effort=high", "-",
    ]  # fmt: skip


def test_codex_command_without_effort_has_no_config_flag(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    cmd = build_command(_task(repo_a, route="codex:gpt-5.5"), repo_a)
    assert cmd == [
        "codex", "exec", "--sandbox", "workspace-write", "-C", str(repo_a),
        "-m", "gpt-5.5", "-",
    ]  # fmt: skip
    assert not any("bypass" in a or "dangerous" in a for a in cmd)


@pytest.mark.parametrize("effort", ["minimal", "low", "medium", "high", "xhigh"])
def test_codex_accepts_allowed_efforts(tmp_path, effort):
    repo_a, _, _ = make_repos(tmp_path)
    cmd = build_command(_task(repo_a, route=f"codex:m:{effort}"), repo_a)
    assert f"model_reasoning_effort={effort}" in cmd


@pytest.mark.parametrize("route", ["codex:m:max", "codex:m:bogus", "codex:"])
def test_codex_rejects_bad_effort_or_missing_model(tmp_path, route):
    repo_a, _, _ = make_repos(tmp_path)
    with pytest.raises(ValueError):
        build_command(_task(repo_a, route=route), repo_a)


def test_codex_prompt_goes_via_stdin_not_argv(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    run = _capture_run()
    dispatch(
        _task(repo_a, route="codex:m:low", prompt="--dangerous x"),
        allowlist=[str(repo_a)],
        run=run,
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
    )
    cmd, kw = run.seen[0]
    assert "--dangerous x" not in cmd and kw["input"] == "--dangerous x"


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
def test_claude_effort_appended(tmp_path, effort):
    repo_a, _, _ = make_repos(tmp_path)
    cmd = build_command(_task(repo_a, route=f"claude:opus:{effort}"), repo_a)
    assert cmd == ["claude", "--model", "opus", "--print", "--output-format",
                   "json", "--effort", effort]  # fmt: skip


@pytest.mark.parametrize("route", ["claude:opus:minimal", "claude:opus:bogus"])
def test_claude_rejects_bad_effort(tmp_path, route):
    repo_a, _, _ = make_repos(tmp_path)
    with pytest.raises(ValueError):
        build_command(_task(repo_a, route=route), repo_a)


def test_claude_effort_prompt_still_via_stdin(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    run = _capture_run()
    dispatch(
        _task(repo_a, route="claude:opus:high", prompt="p"),
        allowlist=[str(repo_a)],
        run=run,
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
    )
    assert run.seen[0][1]["input"] == "p"


# --- B22: dest without doc_type persists raw text ---------------------------


def test_dest_without_doc_type_writes_text_creating_parents(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    dest = repo_a / "nested" / "dir" / "answer.md"
    res = dispatch(
        _task(repo_a, route="claude:haiku"),
        allowlist=[str(repo_a)],
        run=_Out("plain answer"),
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
        dest=dest,
    )
    assert res.status == "ok" and res.output == "plain answer"
    assert dest.read_text(encoding="utf-8") == "plain answer"


# --- B22: route validation accepts codex/claude with optional effort --------


@pytest.mark.parametrize(
    "route",
    [
        "codex:gpt-6-luna",
        "codex:gpt-6-luna:low",
        "claude:opus",
        "claude:opus:high",
        "claude:claude-sonnet-5.5:xhigh",
        "opencode:m/x",
        "opencode:m/x:medium",
        "agy:m",
        "agy:m:high",
    ],
)
def test_alt_routes_accept_supported_routes(tmp_path, route):
    from src.delegate_dispatch import _validate_config

    allow = str(tmp_path.resolve())
    allowlist, alt = _validate_config({"allowlist": [allow], "alt_routes": [route]})
    assert alt == [route]


@pytest.mark.parametrize(
    "route", ["codex:", "codex:-bad", "claude:", "claude:opus:", "bash:rm", "codex:a b"]
)
def test_alt_routes_reject_unsupported_routes(tmp_path, route):
    from src.delegate_dispatch import _validate_config

    allow = str(tmp_path.resolve())
    with pytest.raises(ValueError, match="alt_routes"):
        _validate_config({"allowlist": [allow], "alt_routes": [route]})


# --- B22 security: --dest confinement ----------------------------------------


def _dest_dispatch(tmp_path, dest, doc_type=None, text="plain answer"):
    repo_a, _, _ = make_repos(tmp_path)
    run = _Out(GOOD_DOC if doc_type else text)
    res = dispatch(
        _task(repo_a, route="claude:haiku"),
        allowlist=[str(repo_a)],
        run=run,
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
        doc_type=doc_type,
        dest=dest(repo_a) if callable(dest) else dest,
    )
    return res, run


def _assert_refused(res, run):
    assert (res.status, res.reason) == ("blocked", "dest_not_allowed")
    assert run.calls == 0


@pytest.mark.parametrize("doc_type", [None, "spec"])
def test_dest_outside_repo_is_blocked_before_launch(tmp_path, doc_type):
    outside = tmp_path / "outside" / "x.md"
    res, run = _dest_dispatch(tmp_path, outside, doc_type)
    _assert_refused(res, run)
    assert not outside.exists()


@pytest.mark.parametrize("doc_type", [None, "spec"])
def test_dest_dotdot_escape_is_blocked(tmp_path, doc_type):
    res, run = _dest_dispatch(
        tmp_path, lambda repo: repo / "sub" / ".." / ".." / "esc.md", doc_type
    )
    _assert_refused(res, run)
    assert not (tmp_path / "esc.md").exists()


@pytest.mark.parametrize("doc_type", [None, "spec"])
@pytest.mark.usefixtures("require_symlinks")
def test_dest_existing_symlink_is_blocked(tmp_path, doc_type):
    target = tmp_path / "victim.md"
    target.write_text("keep")

    def link(repo):
        (repo / "link.md").symlink_to(target)
        return repo / "link.md"

    res, run = _dest_dispatch(tmp_path, link, doc_type)
    _assert_refused(res, run)
    assert target.read_text() == "keep"


@pytest.mark.parametrize("doc_type", [None, "spec"])
@pytest.mark.usefixtures("require_symlinks")
def test_dest_parent_symlink_escaping_repo_is_blocked(tmp_path, doc_type):
    outside = tmp_path / "elsewhere"
    outside.mkdir()

    def link(repo):
        (repo / "d").symlink_to(outside, target_is_directory=True)
        return repo / "d" / "new" / "x.md"

    res, run = _dest_dispatch(tmp_path, link, doc_type)
    _assert_refused(res, run)
    assert list(outside.iterdir()) == []


def test_dest_in_core_delegate_out_is_allowed(tmp_path, monkeypatch):
    import src.delegate_dispatch as dd

    monkeypatch.setattr(dd, "CORE", tmp_path / "core")
    dest = tmp_path / "core" / ".frankenbrain" / "delegate-out" / "r.md"
    res, run = _dest_dispatch(tmp_path, dest)
    assert res.status == "ok" and dest.read_text() == "plain answer"


def test_dest_refusal_exits_3_via_cli(tmp_path, monkeypatch):
    import src.delegate_dispatch as dd

    repo_a, _, _ = make_repos(tmp_path)
    cfg = tmp_path / "delegate.toml"
    cfg.write_text(f'allowlist = ["{repo_a.resolve()}"]\n')
    monkeypatch.setattr(dd, "_config_path", lambda: cfg)
    monkeypatch.setattr(dd, "_valid_allow_entry", lambda e: True)
    run = _Out("x")
    code = dd.main(
        [
            "--task-id", "t", "--prompt", "p", "--repo", str(repo_a),
            "--cwd", str(repo_a), "--route", "claude:haiku", "--budget", "1000",
            "--dest", str(tmp_path / "outside.md"), "--log", str(tmp_path / "l"),
        ],
        run=run,
    )  # fmt: skip
    assert code == 3 and run.calls == 0


# --- B22 security: model part must not look like a flag ----------------------


@pytest.mark.parametrize(
    "route",
    [
        "codex:--dangerously-bypass-approvals-and-sandbox",
        "claude:-x",
        "claude:-x:high",
        "codex:-m:low",
        "opencode:-x",
        "agy:--dangerously-skip-permissions",
    ],
)
def test_build_command_rejects_dash_prefixed_model(tmp_path, route):
    repo_a, _, _ = make_repos(tmp_path)
    with pytest.raises(ValueError):
        build_command(_task(repo_a, route=route), repo_a)


class _PlainOut:
    """Fake run returning raw, non-JSON stdout (what `codex exec` prints)."""

    def __init__(self, text):
        self.calls = 0
        self.text = text

    def __call__(self, command, **kw):
        import subprocess

        self.calls += 1
        return subprocess.CompletedProcess(command, 0, self.text, "")


def test_codex_plain_text_output_is_ok_and_persisted(tmp_path):
    # D085: `codex exec` prints its final message as plain text, not JSON.
    # The gate used to classify every codex answer as malformed and drop it.
    repo_a, _, _ = make_repos(tmp_path)
    dest = repo_a / "out.md"
    res = dispatch(
        _task(repo_a, route="codex:m:medium"),
        allowlist=[str(repo_a)],
        run=_PlainOut("# Informe\n\nhallazgo uno\n"),
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
        dest=dest,
    )
    assert res.status == "ok"
    assert dest.read_text() == "# Informe\n\nhallazgo uno\n"


def test_claude_plain_text_output_is_still_malformed(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    run = _PlainOut("not json")
    res = dispatch(
        _task(repo_a, route="claude:haiku"),
        allowlist=[str(repo_a)],
        run=run,
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
    )
    assert res.status == "failed" and "malformed" in res.records[-1].reason


@pytest.mark.parametrize("text", ["", "   \n\t\n"])
def test_codex_empty_output_is_failed_not_ok(tmp_path, text):
    # D085-S6: an exit-0 codex run that printed nothing produced no answer.
    repo_a, _, _ = make_repos(tmp_path)
    dest = repo_a / "out.md"
    res = dispatch(
        _task(repo_a, route="codex:m:medium"),
        allowlist=[str(repo_a)],
        run=_PlainOut(text),
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
        dest=dest,
    )
    assert res.status == "failed" and res.output is None
    assert "malformed" in res.records[-1].reason
    assert not dest.exists()


def test_codex_error_payload_is_not_accepted_as_ok(tmp_path):
    # D085-S6: the existing is_error check applies to codex stdout too.
    repo_a, _, _ = make_repos(tmp_path)
    res = dispatch(
        _task(repo_a, route="codex:m:medium"),
        allowlist=[str(repo_a)],
        run=_PlainOut(json.dumps({"is_error": True, "result": "workspace trust"})),
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
    )
    assert res.status == "failed" and "trust" in res.records[-1].reason


# --- D089: Antigravity print route -------------------------------------------


@pytest.mark.parametrize("effort", [None, "low", "medium", "high", "xhigh", "max"])
@pytest.mark.parametrize("prompt", ["do it", "--dangerously-skip-permissions\ntext"])
def test_agy_command_uses_attached_print_without_bypass(tmp_path, effort, prompt):
    route = "agy:m" + (f":{effort}" if effort else "")
    cmd = build_command(_task(tmp_path, route=route, prompt=prompt), tmp_path)
    flags = ["--effort", effort] if effort else []
    assert cmd == [
        "agy", "--model", "m", "--output-format", "json", *flags,
        f"--print={prompt}",
    ]  # fmt: skip
    assert prompt not in cmd
    assert "--print" not in cmd and "-p" not in cmd
    assert "--dangerously-skip-permissions" not in cmd


@pytest.mark.parametrize("route", ["agy:m:bogus", "agy:m:minimal", "agy:"])
def test_agy_rejects_invalid_effort_or_missing_model(tmp_path, route):
    with pytest.raises(ValueError, match="unknown route"):
        build_command(_task(tmp_path, route=route), tmp_path)


@pytest.mark.parametrize("route", ["agy:m", "agy:m:high"])
def test_agy_route_regex_accepts_optional_effort(route):
    from src.delegate_dispatch import _ROUTE_RE

    assert _ROUTE_RE.fullmatch(route)


@pytest.mark.parametrize(
    "stdout,is_ok",
    [
        (json.dumps({"status": "SUCCESS", "response": GOOD_DOC}), True),
        (json.dumps({"status": "FAILED", "response": GOOD_DOC}), False),
        (json.dumps({"status": "success", "response": GOOD_DOC}), False),
        (json.dumps({"response": GOOD_DOC}), False),
        (json.dumps({"status": None, "response": GOOD_DOC}), False),
        (json.dumps({"status": "SUCCESS", "response": ""}), False),
        (json.dumps({"status": "SUCCESS", "response": " \n\t"}), False),
        (json.dumps({"status": "SUCCESS", "response": None}), False),
        (json.dumps({"status": "SUCCESS", "response": 1}), False),
        (json.dumps({"status": "SUCCESS", "result": GOOD_DOC}), False),
        ('{"status":"SUCCESS","response":', False),
        ("not json", False),
        ("", False),
        ("[]", False),
        ("null", False),
        ('"answer"', False),
    ],
)
@pytest.mark.parametrize("doc_type", [None, "spec"])
def test_agy_output_contract_and_response_persistence(
    tmp_path, stdout, is_ok, doc_type
):
    repo, _, _ = make_repos(tmp_path)
    dest = repo / "out.md"
    res = dispatch(
        _task(repo, route="agy:m"),
        allowlist=[str(repo)],
        run=_PlainOut(stdout),
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
        dest=dest,
        doc_type=doc_type,
    )
    assert res.status == ("ok" if is_ok else "failed")
    assert res.output == (GOOD_DOC if is_ok else None)
    assert dest.exists() == is_ok
    if is_ok:
        assert dest.read_text(encoding="utf-8") == GOOD_DOC


def test_agy_dispatch_uses_task_cwd_without_stdin(tmp_path):
    import subprocess

    repo, _, _ = make_repos(tmp_path)
    cwd = repo / "src"
    cwd.mkdir()
    seen = []
    payload = {
        "conversation_id": "test", "status": "SUCCESS", "response": "answer",
        "num_turns": 1, "usage": {"input_tokens": 2, "output_tokens": 3},
    }  # fmt: skip

    def run(command, **kw):
        seen.append((command, kw))
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")

    res = dispatch(
        _task(repo, cwd=cwd, route="agy:m:high", prompt="--flag"),
        allowlist=[str(repo)],
        run=run,
        budget=Budget(limit=10_000),
        log_path=tmp_path / "l.jsonl",
    )
    assert res.status == "ok" and res.output == "answer"
    cmd, kw = seen[0]
    assert kw["cwd"] == str(cwd.resolve()) and "input" not in kw
    assert cmd[-1] == "--print=--flag"
    assert res.records[-1].tokens == 5


@pytest.mark.parametrize("mode", ["nonzero", "timeout", "trust_denied"])
def test_agy_process_failures_still_fail(tmp_path, mode):
    res, _, _ = _go(tmp_path, mode, route="agy:m")
    assert res.status == "failed" and res.output is None


@pytest.mark.parametrize(
    "effort",
    [None, "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"],
)
def test_muse_command_uses_bounded_workspace_without_bypass(tmp_path, effort):
    route = "muse:model" + (f":{effort}" if effort else "")
    prompt = "--dangerously-skip-permissions\ntext"
    command = build_command(_task(tmp_path, route=route, prompt=prompt), tmp_path)
    flags = ["--reasoning-effort", effort] if effort else []
    assert command == [
        "muse",
        "exec",
        "--json",
        "--model",
        "model",
        *flags,
        "--workspace",
        str(tmp_path),
        "--",
        prompt,
    ]
    assert "--yolo" not in command and "--disable-approval" not in command


@pytest.mark.parametrize(
    "route", ["muse:", "muse:-bad", "muse:model:bogus", "muse:model:", "muse:bad model"]
)
def test_muse_rejects_invalid_route(tmp_path, route):
    from src.delegate_dispatch import _ROUTE_RE

    assert not _ROUTE_RE.fullmatch(route)
    with pytest.raises(ValueError, match="unknown route"):
        build_command(_task(tmp_path, route=route), tmp_path)


@pytest.mark.parametrize("route", ["muse:model", "muse:model:ultra"])
def test_muse_route_is_accepted_for_fallback(tmp_path, route):
    from src.delegate_dispatch import _validate_config

    _, routes = _validate_config(
        {"allowlist": [str(tmp_path.resolve())], "alt_routes": [route]}
    )
    assert routes == [route]


@pytest.mark.parametrize(
    "stdout,expected_status,expected_output",
    [
        ('{"type":"start"}\n{"type":"result","result":"answer"}\n', "ok", "answer"),
        ('{"type":"result","result":""}\n', "failed", None),
        ('{"type":"start"}\nnot json\n', "failed", None),
        ('{"type":"result","is_error":true,"result":"oops"}\n', "failed", None),
    ],
)
def test_muse_jsonl_output_classification(
    tmp_path, stdout, expected_status, expected_output
):
    repo, _, _ = make_repos(tmp_path)
    result = dispatch(
        _task(repo, route="muse:model"),
        allowlist=[str(repo)],
        run=_PlainOut(stdout),
        budget=Budget(limit=10_000),
        log_path=tmp_path / "log.jsonl",
    )
    assert result.status == expected_status
    assert result.output == expected_output


@pytest.mark.parametrize(
    "flags,expected_timeout",
    [
        ([], 600),
        (["--timeout", "45"], 45),
        (["--startup-timeout", "30"], 30),
        (["--startup-timeout", "30", "--timeout", "45"], 45),
    ],
)
def test_cli_timeout_flags_and_output_without_dest(
    tmp_path, monkeypatch, capsys, flags, expected_timeout
):
    import subprocess
    import src.delegate_dispatch as dd

    repo, _, _ = make_repos(tmp_path)
    config = tmp_path / "delegate.toml"
    config.write_text("allowlist = []\n")
    monkeypatch.setattr(dd, "_config_path", lambda: config)
    monkeypatch.setattr(dd, "_valid_allow_entry", lambda entry: True)
    monkeypatch.setattr(dd, "_validate_config", lambda config: ([str(repo)], []))
    seen = []

    def run(command, **options):
        seen.append(options["timeout"])
        return subprocess.CompletedProcess(
            command, 0, json.dumps({"result": "answer"}), ""
        )

    code = dd.main(
        [
            "--task-id",
            "t",
            "--prompt",
            "p",
            "--repo",
            str(repo),
            "--cwd",
            str(repo),
            "--route",
            "claude:haiku",
            "--budget",
            "1000",
            "--log",
            str(tmp_path / "log.jsonl"),
            *flags,
        ],
        run=run,
    )
    assert code == 0
    assert seen == [expected_timeout]
    assert json.loads(capsys.readouterr().out)["output"] == "answer"


def test_muse_deltas_require_success_and_prefer_final_text():
    from src.delegate_dispatch import _extract_muse_text

    stream = (
        '{"payload_type":"run.output.delta","payload":{"delta":"ho"}}\n'
        '{"payload_type":"run.output.delta","payload":{"delta":"la"}}\n'
    )
    done = (
        '{"payload_type":"run.terminal.completed","payload":{"terminal":"completed"}}'
    )
    assert _extract_muse_text(stream) is None
    assert _extract_muse_text(stream + done) == "hola"
    assert (
        _extract_muse_text(stream + done.replace("}}", ',"text":"final"}}')) == "final"
    )
    assert _extract_muse_text(stream + done.replace("completed", "failed")) is None
    assert _extract_muse_text(stream.replace('"ho"', "null") + done) is None


def test_muse_native_windows_text_chunks():
    from src.delegate_dispatch import _extract_muse_text

    chunk = '{"payload_type":"run.output.delta","payload":{"text":"hola"}}\n'
    done = (
        '{"payload_type":"run.terminal.completed","payload":{"terminal":"completed"}}'
    )
    assert _extract_muse_text(chunk + done) == "hola"
    assert _extract_muse_text(chunk + done.replace("}}", ',"text":"hola"}}')) == "hola"


def test_dispatch_writes_live_and_final_delegate_state(tmp_path):
    import subprocess
    from src import delegate_dispatch as dd

    repo = tmp_path / "repo"
    repo.mkdir()
    state_file = repo / ".frankenbrain" / "delegate-state" / "d110-council-r2.json"
    observed = {}

    def run(command, **kwargs):
        assert state_file.is_file()
        observed.update(json.loads(state_file.read_text(encoding="utf-8")))
        return subprocess.CompletedProcess(command, 0, "final answer", "")

    task = dd.DelegationTask(
        task_id="d110-council-r2",
        prompt="SECRET_PROMPT_DO_NOT_LEAK",
        repo=str(repo),
        cwd=str(repo),
        agent="codex",
        route="codex:gpt-5.4:high",
    )
    res = dd.dispatch(
        task,
        allowlist=[str(repo)],
        run=run,
        budget=dd.Budget(limit=1000),
        log_path=tmp_path / "log.jsonl",
    )
    assert res.status == "ok"
    assert observed["status"] == "running"
    assert observed["provider"] == "codex"
    assert observed["model"] == "gpt-5.4"
    assert "SECRET_PROMPT_DO_NOT_LEAK" not in json.dumps(observed)
    final = json.loads(state_file.read_text(encoding="utf-8"))
    assert final["status"] == "done"
    assert final["reason"] == "ok"


def test_dispatch_marks_failed_delegate_state(tmp_path):
    from src import delegate_dispatch as dd

    repo = tmp_path / "repo"
    repo.mkdir()
    state_file = repo / ".frankenbrain" / "delegate-state" / "fail-task.json"

    def run(command, **kwargs):
        raise OSError("boom")

    task = dd.DelegationTask(
        task_id="fail-task",
        prompt="hello",
        repo=str(repo),
        cwd=str(repo),
        agent="muse",
        route="muse:claude-sonnet:medium",
    )
    res = dd.dispatch(
        task,
        allowlist=[str(repo)],
        run=run,
        budget=dd.Budget(limit=1000),
        log_path=tmp_path / "log.jsonl",
    )
    assert res.status == "failed"
    final = json.loads(state_file.read_text(encoding="utf-8"))
    assert final["status"] == "failed"
    assert final["reason"] == "spawn_error"
