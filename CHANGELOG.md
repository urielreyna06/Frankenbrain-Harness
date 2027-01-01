# Changelog — FrankenBrain Harness

All notable changes to the public **FrankenBrain Harness** distribution follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Upstream Watch
- Added `src/scheduled_jobs.py`: runs the scheduled jobs on Linux and installs them as `systemd --user` timers or Windows tasks. The default `upstream-watch` job is read-only.
- The public `harvest-manifest.json` now lists the watched public upstreams, so each clone can check them on its own.
- `src.upstream_prepare` writes a short `<date>-resumen.md` and exits 3 when no upstream answers (for example, without `gh auth login`).

### Orca plugins
- Added `src/orca_plugin_sync.py` and the daily `plugin-sync` job: merges new upstream releases into locally modified Orca plugins. It stops on conflicts, new test failures or new permissions. `--versions` lists the installed states and `--restore` goes back to one. Without those plugin folders it does nothing.

### Linux
- Added `src/linux_units.py`: installs the board and the learning and repair lanes as `systemd --user` units. The lanes stay off until you pass `--windows-disabled`, so they never run on two machines at once.

### Fixed
- `src/local_ci.py` used the system Python instead of the virtual environment on Linux, which failed 4 of its checks.
- The `lane_runner` tests used fixed dates and started failing 8 days later.
- Five Python files were published with Windows line endings.
- `tests/test_vault_template.py` failed in the full suite since 1.1.0 because it rejected the starter `decision-log.md`.
- `.gitignore` now covers `config/orchestration-preauth.json`.
- Fresh clones no longer show the `bin/*.cmd` files as modified, which could have aborted a later `git pull`.
- `src/lane_runner.py` required the Windows variable `SYSTEMROOT` and always aborted on Linux.
- `src/rea_windows.py` now rejects a config when the new section would land inside a multiline string.
- `src/upstream_apply.py` can apply plugin updates again: it accepts pins with a sha suffix and reads the version from the current `claude plugin list` format.
- `src/quota_status.py` no longer shows Muse as blocked when it has not been used yet, and `src/delegate_run.py` can start parallel stages of one item on Windows.

## [1.1.1] — 2026-12-29

### Harness Contract
- Persisted the mandatory 6-section ordered closing brief (`Brief general`, `Qué hiciste`, `Qué no hiciste`, `Qué te bloquea`, `Qué falta por hacer`, `Pasos recomendados`) across every CLI consuming the harness via `AGENTS.md` and `src/session_bootstrap.py` (`SessionStart` hook).

## [1.1.0] — 2026-12-29

### Security & Privacy Hardening
- Removed machine-specific paths and personal identifiers from distributed skills, agents, examples, docs, and tests (`codex-e2-specialists`, `orca-workflow`, `vault-metadata-audit`, `fbk-orchestration`, `doc-drift`, `.env.skills.example`, `AGENT.md`, `docs/installation/*`).
- Expanded `src/privacy_guard.py` Rule B to mechanically block hardcoded Windows user paths (`C:\Users\<user>`), Linux home paths (`/home/<user>/`), and WSL drive mounts (`/mnt/<drive>`) inside `vault/30_Skills/skills/`, `vault/30_Skills/agents/`, `templates/vault/`, and `.env.skills.example`.
- Added offline SAST + secrets check (`src/security_check.py --offline`) to the mirror publish gate in `src/harness_sync.py` alongside `privacy_guard` and `secrets_gate` (fail-closed).
- Excluded core-only publisher files (`bin/fbk-harness-sync-auto.ps1`, `src/harness_sync.py`, `tests/test_harness_sync*.py`) and personal preauthorization (`config/orchestration-preauth.json`; replaced by opt-in `config/orchestration-preauth.example.json` so public users start safe-by-default).

### Replicability & Dual-OS (Windows + Linux/CachyOS)
- Exported portable starter vault contracts and empty schema-valid ledgers from `templates/vault/` so fresh public clones resolve `vault/` and pass `python -m src.local_ci --fast` (11/11 PASS) and, after `./bootstrap.sh` or `python -m src.vault_graph`, `python -m src.status` (4/4 OK) without any personal memory.
- Exported missing runtime artifacts required for standalone replication: `.frankenbrain/frankenbrain-workspace.yaml` (rewritten to `frankenbrain-harness` / `Frankenbrain-Harness` and trackable via `.frankenbrain/*` + exception), `pytest.ini`, `.gitattributes`, `.claude-plugin/marketplace.json`, `.agents/plugins/marketplace.json`, `.claude/commands/`, `docs/installation/`, `docs/CACHYOS-RESUME.md`, and `config/*.json` (`hardstop-policy.json`, `workload-routing.json`, `council-routes.json`, `orchestration-preauth.example.json`, `security-ignore.json`).
- Preserved POSIX executable git modes (`100755`) across `bootstrap.sh`, `bin/fbk*`, `hooks/*`, and `githooks/pre-push` during Windows-to-mirror sync so Linux/CachyOS clones run immediately without `Permission denied`.
- Hardened `bootstrap.sh` with atomic `O_EXCL|O_NOFOLLOW` file creation for local config and Linux `.venv/bin/python` preference in bash hooks and `hooks/codex_hook.py` (PEP 668 compatible).
- Aligned plugin manifest versions (`1.1.0`) and repository URLs to `urielreyna06/Frankenbrain-Harness`; verified `claude plugin validate` passes.

## [1.0.0 – 1.0.9] — 2026-12-19 to 2026-12-29
- Initial public release of FrankenBrain Harness bridges, skills, agents, hooks, local CI gates, and automated mirror syncs.
