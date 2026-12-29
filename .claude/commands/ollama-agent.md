Run the local read-only Ollama loop over the vault (`src/ollama_bridge.py`) with a
given prompt, and report the result. This runtime choice (D using A — see vault
`00_System/decision-log.md`, 2026-08-13) is the mechanical tier of the project's
runtime: use it for graph lookups, note reads, and drift checks a local model can
do without burning frontier-model tokens.

## Invocation

```bash
cd "${FRANKENBRAIN_ROOT:-.}"
source .venv/bin/activate

python3 -m src.ollama_bridge \
  --model qwen3:1.7b \
  --prompt "$ARGUMENTS" \
  --max-steps 5 \
  --per-step-timeout 180
```

`$ARGUMENTS` is everything the operator typed after `/ollama-agent`. If it is
empty, ask what they want investigated instead of guessing.

## Examples

```
/ollama-agent What notes connect to the decision-log note in the vault graph?
/ollama-agent Audit the graph for drift and report what you found.
/ollama-agent Read 00_System/backlog.md and summarize it briefly.
```

## Before running

**Do not phrase the prompt as multiple explicit steps** ("first X, then Y, then
Z"). With `qwen3:1.7b` this reliably makes the model hallucinate the whole
trajectory in one turn instead of waiting for real tool feedback — verified 3/3
in testing (see `docs/ollama-agent-manual.md#4-ejemplos-que-funcionan-probados-en-vivo`).
Pass a single, natural question; the model chains tool calls on its own across
real turns.

## After running

Report the result plainly: `exit_code`, `reason`, and `final_message` if present.
If `exit_code` is nonzero, say which failure it was (see the exit-code table in
`docs/ollama-agent-manual.md#3-cómo-invocarlo`) — do not just say "it failed".

This loop is read-only and cannot write to the vault or the repo. It never
needs `--force`, never touches git, and there is nothing here to confirm before
running — it cannot cause an irreversible change.

## Reference

- `docs/ollama-agent-manual.md` — full manual: flags, exit codes, telemetry,
  known limitations.
- vault `10_Specs/spec-ollama-bridge.md` — the technical contract.
