# DEV UPDATE schema (conductor output)

The conductor must return exactly this structure, fenced as a JSON block so the
bridge can parse it. No prose outside the block.

```json
{
  "cycle": <int>,
  "summary": "<one-line status of the loop right now>",
  "next_task": {
    "title": "<short imperative title>",
    "model": "<one of: glm-5.2:cloud | qwen3:8b | deepseek-r1:14b | qwen3-vl:8b | llama3.2:3b | nomic-embed-text>",
    "steps": ["<concrete step 1>", "<step 2>", "..."],
    "verifies_via": "<tests | logs | browser | api | runtime>",
    "destructive": false
  },
  "review": {
    "last_cycle_ok": true,
    "notes": "<what the conductor checked and concluded>"
  },
  "verified": false
}
```

Field rules:
- `verified` is `true` ONLY if `state/*` contains real proof. Default `false`.
- `destructive` must be `false`. If the task needs a destructive action, refuse and
  pick a safer step instead.
- `model` selects which local brain should perform the task. The local agent
  harness is responsible for actually invoking it.