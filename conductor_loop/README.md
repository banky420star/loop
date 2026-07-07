# Conductor Loop

A no-copy bridge between a conductor model and the local agent workspace.
Removes the manual clipboard relay (ChatGPT ⇄ terminal) by reading goal + state
from files, asking the conductor model for the next structured task, and writing
the result back to disk for the local agent to act on.

## Layers

```
goal.md  +  state/*   →   bridge.py   →   conductor model (API)   →   out/*  +  history/cycle_XXX.md
```

- **conductor model** = `glm-5.2:cloud` (strategy brain).
- **local agent crew** = `qwen3:8b` (coding), `deepseek-r1:14b` (reasoning),
  `qwen3-vl:8b` (vision), `llama3.2:3b` (logs), `nomic-embed-text` (memory).
- The bridge does **not** drive a browser UI. Everything is files + a single API call.

## Files

| Path | Purpose |
|---|---|
| `goal.md` | The objective the loop is driving toward. |
| `.env` | Runtime config (copy from `.env.example`). Not committed. |
| `bridge.py` | The bridge itself. |
| `prompts/conductor_system.md` | System prompt for the conductor model. |
| `prompts/dev_update_schema.md` | The structured DEV UPDATE format the conductor must return. |
| `state/` | Fresh artifacts the local agent writes each cycle (logs, tests, diff, browser, screenshot path). |
| `out/next_task.md` | The conductor's next task for the local agent. |
| `out/review.md` | The conductor's review of the last cycle. |
| `out/status.json` | Machine-readable cycle status. |
| `history/cycle_XXX.md` | Full snapshot of every cycle. |

## Usage

```bash
# Dry run — no model call, just exercises the file plumbing.
python3 conductor_loop/bridge.py --dry-run

# Live run — calls the configured conductor model.
cp conductor_loop/.env.example conductor_loop/.env
python3 conductor_loop/bridge.py
```

## Safety
- Dry-run by default (`AUTO_EXECUTE=false`).
- Never auto-executes destructive commands — the bridge only *writes a task*;
  the local agent (a human or a separate runner) decides whether to execute it.
- Never claims success unless verified.