"""Offline tests for src.upstream_prepare (D046 escalon 2, spec 014)."""

import json

import pytest

from src import upstream_prepare as up

TODAY = "2026-12-05"
FULL_SHA = "90606c8315ee09cafc303515c5f33024db6b9882"


def piece(pid, repo, pin, verdict="Reference"):
    return {
        "id": pid,
        "kind": "tooling",
        "source": {"repo": f"github.com/{repo}", "pin": pin, "license": "MIT"},
        "harvest": {"local_path": "x"},
        "verdict": verdict,
    }


def manifest_text(pieces):
    return json.dumps({"schema_version": "1", "pieces": pieces})


def write_manifest(tmp_path, pieces):
    path = tmp_path / "harvest-manifest.json"
    path.write_text(manifest_text(pieces), encoding="utf-8")
    return path


class FakeGh:
    """Maps a gh api path prefix to (data, error); records every call."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, path):
        self.calls.append(path)
        for prefix, answer in self.routes.items():
            if path.startswith(prefix):
                return answer
        return None, "404 not found"


def commit(subject):
    return {"commit": {"message": subject + "\n\nbody"}}


def compare(subjects, files=()):
    return {
        "total_commits": len(subjects),
        "commits": [commit(s) for s in subjects],
        "files": [f if isinstance(f, dict) else {"filename": f} for f in files],
    }


def report_for(pieces, gh):
    return up.build_report(up.load_pieces_from_text(manifest_text(pieces)), gh, TODAY)


def run_one(pin, tag, cmp=None, pid="spec-kit", repo="o/r"):
    routes = {f"repos/{repo}/releases/latest": ({"tag_name": tag}, None)}
    if cmp is not None:
        routes[f"repos/{repo}/compare/"] = (cmp, None)
    gh = FakeGh(routes)
    return report_for([piece(pid, repo, pin)], gh)["items"][0], gh


@pytest.mark.parametrize(
    "pin,version,sha",
    [
        ("v1.18.32", (1, 18, 32), None),
        ("rea-agents-6.7.0", (6, 7, 0), None),
        ("0.40.19 (Windows)", (0, 40, 19), None),
        (f"2.2.3 (sha={FULL_SHA})", (2, 2, 3), FULL_SHA),
        ("1.4.281 (skill 0717478)", (1, 4, 281), None),
        ("8b09a9d (2026-08-23)", None, "8b09a9d"),
        ("c79d5832", None, "c79d5832"),
    ],
)
def test_parse_pin_is_lenient(pin, version, sha):
    parsed = up.parse_pin(pin)
    assert parsed.version == version
    assert parsed.sha == sha


def test_no_change_when_latest_equals_pin():
    item, gh = run_one("1.2.3 (sha=67e0f729)", "v1.2.3")
    assert item["verdict"] == "sin cambios"
    assert not any("/compare/" in c for c in gh.calls)


def test_patch_with_clean_diff_is_lista_with_full_proposal():
    item, gh = run_one(
        "1.2.2", "v1.2.3", compare(["fix: typo", "docs: readme"], ["src/a.py"])
    )
    assert item["verdict"] == "lista"
    assert item["flags"] == []
    assert (item["current"], item["latest"]) == ("1.2.2", "1.2.3")
    assert item["commits"] == 2
    assert item["subjects"] == ["fix: typo", "docs: readme"]
    prop = item["proposal"]
    assert "uv tool upgrade specify-cli" in prop["update"]
    assert ".frankenbrain/backups/upstreams/2026-12-05/spec-kit/" in prop["backup"]
    assert "specify-cli" in prop["rollback"] and "1.2.2" in prop["rollback"]
    assert any("local_ci --fast" in v for v in prop["verify"])
    assert any("repos/o/r/compare/" in c for c in gh.calls)


def test_major_bump_is_revisar_with_evidence():
    item, _ = run_one("1.9.0", "v2.0.0", compare(["feat: new"], ["a.py"]))
    assert item["verdict"] == "revisar"
    flags = {f["flag"]: f["evidence"] for f in item["flags"]}
    assert "major" in flags and "1" in flags["major"] and "2" in flags["major"]


@pytest.mark.parametrize(
    "subject",
    ["BREAKING: drop api", "refactor(core)!: rename", "a breaking change here"],
)
def test_breaking_subject_is_revisar(subject):
    item, _ = run_one("1.0.0", "v1.0.1", compare([subject], ["a.py"]))
    assert item["verdict"] == "revisar"
    assert [f["flag"] for f in item["flags"]] == ["breaking"]
    assert subject in item["flags"][0]["evidence"]


def test_hooks_file_changed_is_revisar():
    item, _ = run_one("1.0.0", "v1.0.1", compare(["fix"], ["hooks/hooks.json", "x.py"]))
    assert item["verdict"] == "revisar"
    flag = item["flags"][0]
    assert flag["flag"] == "hooks-or-permissions"
    assert "hooks/hooks.json" in flag["evidence"]


def test_package_json_flags_install_scripts():
    plain = {"filename": "package.json", "patch": '+  "version": "1.0.1"'}
    item, _ = run_one("1.0.0", "v1.0.1", compare(["bump"], [plain]))
    assert item["verdict"] == "revisar"
    assert item["flags"][0]["flag"] == "install-scripts"
    assert "package.json changed" in item["flags"][0]["evidence"]

    adds = {"filename": "package.json", "patch": '+    "postinstall": "node x.js"'}
    item, _ = run_one("1.0.0", "v1.0.1", compare(["bump"], [adds]))
    assert "postinstall" in item["flags"][0]["evidence"]


def test_license_change_is_detenida():
    item, _ = run_one("1.0.0", "v1.0.1", compare(["relicense"], ["LICENSE.md"]))
    assert item["verdict"] == "detenida"
    assert item["flags"][0]["flag"] == "license"


def test_dangerously_subject_is_detenida():
    item, _ = run_one(
        "1.0.0",
        "v1.0.1",
        compare(["feat: add --dangerously-skip-permissions default"], ["a.py"]),
    )
    assert item["verdict"] == "detenida"
    assert item["flags"][0]["flag"] == "hooks-or-permissions"
    assert "dangerously" in item["flags"][0]["evidence"]


def test_fetch_error_is_error_and_others_still_processed():
    gh = FakeGh({"repos/ok/repo/releases/latest": ({"tag_name": "2.0.0"}, None)})
    report = report_for(
        [piece("pytest", "bad/repo", "1.0.0"), piece("black", "ok/repo", "2.0.0")], gh
    )
    by_id = {i["id"]: i for i in report["items"]}
    assert by_id["pytest"]["verdict"] == "error"
    assert by_id["pytest"]["error"]
    assert by_id["black"]["verdict"] == "sin cambios"
    assert report["counts"]["error"] == 1


def test_releases_missing_falls_back_to_newest_tag():
    gh = FakeGh(
        {
            "repos/o/r/tags": (
                [{"name": "9.0.3"}, {"name": "9.1.0"}, {"name": "rc"}],
                None,
            ),
            "repos/o/r/compare/": (compare(["feat: x"], ["a.py"]), None),
        }
    )
    item = report_for([piece("pytest", "o/r", "9.0.3")], gh)["items"][0]
    assert (item["latest"], item["verdict"]) == ("9.1.0", "lista")
    assert "pytest==9.1.0" in item["proposal"]["update"]
    assert "requirements.txt" in item["proposal"]["update"]


def test_skip_piece_is_ignorada_without_network():
    gh = FakeGh({})
    report = report_for([piece("stripe", "o/r", "1.0.0", "Skip")], gh)
    assert report["items"][0]["verdict"] == "ignorada"
    assert gh.calls == []


def test_pieces_without_github_repo_or_pin_are_not_listed():
    pieces = [
        piece("a", "o/r", "1.0.0"),
        {
            "id": "qwen3:1.7b",
            "kind": "model",
            "source": {"repo": "Alibaba Qwen", "pin": "1.7b"},
        },
        {
            "id": "nopin",
            "kind": "pattern",
            "source": {"repo": "github.com/o/p", "pin": None},
        },
    ]
    found = up.load_pieces_from_text(manifest_text(pieces))
    assert [p["id"] for p in found] == ["a"]


def test_repo_with_trailing_path_text_still_resolves():
    raw = piece("t", "o/r", "8afc8e57")
    raw["source"]["repo"] = "github.com/o/r (sdk/, PyPI x)"
    found = up.load_pieces_from_text(manifest_text([raw]))
    assert found[0]["repo"] == "o/r"


def test_sha_pin_compares_by_commit():
    pieces = [piece("hermes", "o/r", "8b09a9d (2026-08-23)")]
    same = FakeGh({"repos/o/r/commits/HEAD": ({"sha": "8b09a9d" + "0" * 33}, None)})
    assert report_for(pieces, same)["items"][0]["verdict"] == "sin cambios"

    newer = FakeGh(
        {
            "repos/o/r/commits/HEAD": ({"sha": "ffff" * 10}, None),
            "repos/o/r/compare/8b09a9d...": (compare(["fix: y"], ["a.py"]), None),
        }
    )
    item = report_for(pieces, newer)["items"][0]
    assert item["verdict"] == "lista"
    assert item["mechanism"] == "manual"
    assert item["latest"] == ("ffff" * 10)[:12]


def test_report_rewrite_same_day_is_idempotent(tmp_path):
    manifest = write_manifest(tmp_path, [piece("pytest", "o/r", "9.0.3")])
    gh = FakeGh({"repos/o/r/releases/latest": ({"tag_name": "9.0.3"}, None)})
    out = tmp_path / "out"
    args = ["--manifest", str(manifest), "--out", str(out)]
    assert up.main(args, fetch=gh, today=TODAY) == 0
    assert up.main(args, fetch=gh, today=TODAY) == 0
    assert sorted(p.name for p in out.iterdir()) == [
        f"{TODAY}-resumen.md",
        f"{TODAY}.json",
        f"{TODAY}.md",
    ]
    data = json.loads((out / f"{TODAY}.json").read_text(encoding="utf-8"))
    assert data["counts"] == {"sin cambios": 1}
    md = (out / f"{TODAY}.md").read_text(encoding="utf-8")
    assert "sin cambios: 1" in md and "pytest" in md


def test_cli_only_filters_and_json_flag(tmp_path, capsys):
    manifest = write_manifest(
        tmp_path, [piece("pytest", "o/r", "9.0.3"), piece("black", "o/b", "1.0.0")]
    )
    gh = FakeGh({"repos/o/r/releases/latest": ({"tag_name": "9.0.3"}, None)})
    code = up.main(
        [
            "--manifest",
            str(manifest),
            "--out",
            str(tmp_path / "o"),
            "--only",
            "pytest",
            "--json",
        ],
        fetch=gh,
        today=TODAY,
    )
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert [i["id"] for i in printed["items"]] == ["pytest"]


def test_cli_exit_2_when_manifest_unreadable(tmp_path):
    code = up.main(
        ["--manifest", str(tmp_path / "nope.json"), "--out", str(tmp_path / "o")],
        fetch=FakeGh({}),
        today=TODAY,
    )
    assert code == 2
    assert not (tmp_path / "o").exists()


def test_real_fetcher_without_gh_reports_error(monkeypatch):
    monkeypatch.setattr(up.shutil, "which", lambda name: None)
    data, err = up.gh_fetch("repos/o/r")
    assert data is None and "gh" in err


def test_real_fetcher_parses_json_and_reports_failures(monkeypatch):
    monkeypatch.setattr(up.shutil, "which", lambda name: "gh")
    calls = []

    class Done:
        def __init__(self, code, out, err=""):
            self.returncode, self.stdout, self.stderr = code, out, err

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return Done(0, '{"a": 1}') if cmd[-1] == "ok" else Done(1, "", "HTTP 404")

    monkeypatch.setattr(up.subprocess, "run", fake_run)
    assert up.gh_fetch("ok") == ({"a": 1}, None)
    assert up.gh_fetch("bad") == (None, "HTTP 404")
    assert calls[0][0] == ["gh", "api", "ok"] and calls[0][1]["timeout"]


def test_all_failed_exits_3_so_a_missing_login_is_visible(tmp_path):
    manifest = tmp_path / "m.json"
    manifest.write_text(
        json.dumps(
            {
                "pieces": [
                    {"id": "x", "source": {"repo": "github.com/a/b", "pin": "1.0"}}
                ]
            }
        ),
        encoding="utf-8",
    )
    argv = ["--manifest", str(manifest), "--out", str(tmp_path)]
    code = up.main(argv, fetch=lambda path: (None, "no auth"), today="2026-01-05")
    assert code == 3


def test_nothing_to_check_is_an_error(tmp_path):
    manifest = write_manifest(tmp_path, [piece("pytest", "o/r", "9.0.3")])
    argv = ["--manifest", str(manifest), "--out", str(tmp_path / "o")]
    assert up.main(argv + ["--only", "typo"], fetch=FakeGh({}), today=TODAY) == 2
    manifest.write_text('{"pieces": []}', encoding="utf-8")
    assert up.main(argv, fetch=FakeGh({}), today=TODAY) == 2


def test_summary_lists_only_what_moved():
    base = {"repo": "a/b", "current": "1", "latest": "2", "flags": []}
    items = [
        {**base, "id": "moved", "verdict": "lista"},
        {**base, "id": "same", "verdict": "sin cambios"},
    ]
    text = up.render_summary({"date": "d", "counts": {"lista": 1}, "items": items})
    assert "moved" in text and "same" not in text
