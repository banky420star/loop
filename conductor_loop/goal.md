# Goal

> One- or two-sentence statement of what this conductor loop is driving toward.
> Replace this placeholder with the real objective before running a live cycle.

**Goal:** Wire the no-copy conductor bridge into the live project workflow so it can
collect logs, diffs, test output, and browser state automatically, then drive the next
task without manual clipboard relay between ChatGPT and the local agent.

## Constraints
- Main active agent brain: `glm-5.2:cloud` (cloud, long-horizon engineering).
- Local crew runs on a 16 GB Apple M4 — stay in the 8B–14B tier.
- Never auto-execute destructive commands.
- Never claim success unless verified by tests, logs, browser state, API response, or runtime proof.