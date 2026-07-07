#!/usr/bin/env python3
"""
Conductor bridge — no-copy link between a conductor model and the local workspace.

Reads goal + state files, asks the conductor model for the next structured task,
and writes the result to out/ and history/. Dry-run by default; never auto-executes
destructive commands; never claims success without verified proof.

No third-party dependencies. Python 3.8+.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Tuple

# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
ROOT = Path(__file__).resolve().parent
GOAL_FILE = ROOT / "goal.md"
STATE_DIR = ROOT / "state"
OUT_DIR = ROOT / "out"
HISTORY_DIR = ROOT / "history"
PROMPTS_DIR = ROOT / "prompts"
ENV_FILE = ROOT / ".env"

STATE_FILES = [
    "latest_logs.txt",
    "latest_test_output.txt",
    "latest_git_diff.patch",
    "latest_browser_state.md",
    "latest_screenshot_path.txt",
]

OLLAMA_CHAT_URL = "http://localhost:11434/api/chat"


# --------------------------------------------------------------------------- #
# .env loader (minimal, no external deps)
# --------------------------------------------------------------------------- #
def load_env(path: Path = ENV_FILE) -> Dict[str, str]:
    env: Dict[str, str] = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        env[key.strip()] = value.strip().strip('"').strip("'")
    return env


def cfg(key: str, default: str = "") -> str:
    """Read a config value from os.environ first, then loaded .env."""
    return os.environ.get(key) or ENV_CACHE.get(key, default)


ENV_CACHE: Dict[str, str] = {}
ENV_CACHE = load_env()


# --------------------------------------------------------------------------- #
# Readers
# --------------------------------------------------------------------------- #
def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except OSError as exc:
        return f"[error reading {path.name}: {exc}]"


def read_goal() -> str:
    if not GOAL_FILE.exists():
        sys.exit(f"[bridge] missing required file: {GOAL_FILE}")
    return read_text(GOAL_FILE)


def read_state() -> str:
    """Concatenate every state file (only those that exist)."""
    if not STATE_DIR.exists():
        return "[no state directory]"
    parts: List[str] = []
    for name in sorted(os.listdir(STATE_DIR)):
        p = STATE_DIR / name
        if not p.is_file():
            continue
        content = read_text(p).strip()
        parts.append(f"### state/{name}\n{content if content else '(empty)'}")
    return "\n\n".join(parts) if parts else "[state directory empty]"


def next_cycle_number() -> int:
    if not HISTORY_DIR.exists():
        return 1
    nums = []
    for entry in os.listdir(HISTORY_DIR):
        if entry.startswith("cycle_") and entry.endswith(".md"):
            stem = entry[len("cycle_"):-len(".md")]
            if stem.isdigit():
                nums.append(int(stem))
    return (max(nums) + 1) if nums else 1


# --------------------------------------------------------------------------- #
# Conductor call
# --------------------------------------------------------------------------- #
def call_conductor(system_prompt: str, user_message: str, model: str) -> str:
    payload = json.dumps(
        {
            "model": model,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "options": {"temperature": 0.4},
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        OLLAMA_CHAT_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        sys.exit(
            f"[bridge] cannot reach Ollama at {OLLAMA_CHAT_URL}: {exc}\n"
            f"         Is `ollama serve` running? Or run with --dry-run."
        )
    except json.JSONDecodeError as exc:
        sys.exit(f"[bridge] Ollama returned non-JSON response: {exc}")

    # /api/chat returns {"message": {"content": "..."}} when stream=false.
    message = data.get("message") or {}
    content = message.get("content") or data.get("response") or ""
    if not content:
        sys.exit(f"[bridge] empty content from conductor. Full response: {data}")
    return content


def extract_json_block(text: str) -> Dict[str, Any]:
    """Pull the first ```json ... ``` fenced block (or first bare {...}) from text."""
    fence = text.find("```json")
    if fence != -1:
        start = text.find("\n", fence) + 1
        end = text.find("```", start)
        candidate = text[start:end].strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end == -1:
            return {}
        candidate = text[start:end + 1].strip()
    try:
        return json.loads(candidate)
    except json.JSONDecodeError as exc:
        sys.exit(f"[bridge] conductor output was not valid JSON: {exc}\nRaw:\n{text[:1000]}")


# --------------------------------------------------------------------------- #
# Writers
# --------------------------------------------------------------------------- #
def write_next_task(task: Dict[str, Any]) -> None:
    nt = task or {}
    steps = nt.get("steps", []) or []
    body = [
        f"# Next task (cycle {nt.get('cycle', '?')})",
        f"**Title:** {nt.get('title', '(none)')}",
        f"**Model:** {nt.get('model', '?')}",
        f"**Verifies via:** {nt.get('verifies_via', '?')}",
        f"**Destructive:** {nt.get('destructive', False)}",
        "",
        "## Steps",
    ]
    if steps:
        for i, s in enumerate(steps, 1):
            body.append(f"{i}. {s}")
    else:
        body.append("(no steps returned)")
    (OUT_DIR / "next_task.md").write_text("\n".join(body) + "\n", encoding="utf-8")


def write_review(review: Dict[str, Any], summary: str) -> None:
    rv = review or {}
    body = [
        "# Review",
        f"**Summary:** {summary}",
        f"**Last cycle OK:** {rv.get('last_cycle_ok', '?')}",
        f"**Verified:** {rv.get('verified', '?')}",
        "",
        "## Notes",
        rv.get("notes", "(none)"),
    ]
    (OUT_DIR / "review.md").write_text("\n".join(body) + "\n", encoding="utf-8")


def write_status(payload: Dict[str, Any]) -> None:
    (OUT_DIR / "status.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )


def write_history(cycle: int, payload: Dict[str, Any], raw: str) -> None:
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    body = [
        f"# Cycle {cycle}",
        f"timestamp: {payload.get('timestamp', '')}",
        f"mode: {payload.get('mode', '')}",
        f"conductor: {payload.get('conductor_model', '')}",
        "",
        "## Goal",
        payload.get("goal", ""),
        "",
        "## State snapshot",
        payload.get("state", ""),
        "",
        "## Raw conductor output",
        raw,
        "",
        "## Parsed",
        "```json",
        json.dumps(payload.get("parsed", {}), indent=2),
        "```",
    ]
    (HISTORY_DIR / f"cycle_{cycle:03d}.md").write_text(
        "\n".join(body) + "\n", encoding="utf-8"
    )


# --------------------------------------------------------------------------- #
# Dry-run stub
# --------------------------------------------------------------------------- #
def dry_run_task(cycle: int) -> Tuple[str, Dict[str, Any]]:
    stub = {
        "cycle": cycle,
        "summary": "DRY RUN — no model call made. File plumbing exercised only.",
        "next_task": {
            "title": "Populate state/ files for the first live cycle",
            "model": cfg("LOCAL_CODING_MODEL", "qwen3:8b"),
            "steps": [
                "Run the project's log/test/diff/browser collectors.",
                "Write fresh artifacts into conductor_loop/state/.",
                "Re-run bridge.py without --dry-run.",
            ],
            "verifies_via": "logs",
            "destructive": False,
        },
        "review": {
            "last_cycle_ok": True,
            "notes": "Dry run: nothing was verified. State files appear empty/unpopulated.",
        },
        "verified": False,
    }
    return "```json\n" + json.dumps(stub, indent=2) + "\n```", stub


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> int:
    parser = argparse.ArgumentParser(description="Conductor bridge (no-copy).")
    parser.add_argument("--dry-run", action="store_true", help="Skip the model call; write a stub task.")
    parser.add_argument("--model", default=None, help="Override CONDUCTOR_MODEL.")
    args = parser.parse_args()

    # Ensure output dirs exist.
    for d in (OUT_DIR, HISTORY_DIR, STATE_DIR, PROMPTS_DIR):
        d.mkdir(parents=True, exist_ok=True)

    cycle = next_cycle_number()
    mode = "dry-run" if args.dry_run else "live"

    goal = read_goal()
    state = read_state()
    system_prompt = read_text(PROMPTS_DIR / "conductor_system.md")
    schema_doc = read_text(PROMPTS_DIR / "dev_update_schema.md")
    if not system_prompt:
        sys.exit(f"[bridge] missing {PROMPTS_DIR / 'conductor_system.md'}")

    conductor_model = args.model or cfg("CONDUCTOR_MODEL", "glm-5.2:cloud")

    if args.dry_run:
        raw, parsed = dry_run_task(cycle)
    else:
        user_message = (
            f"## Goal\n{goal}\n\n"
            f"## Current state\n{state}\n\n"
            f"## Output schema\n{schema_doc}\n\n"
            f"Return the DEV UPDATE as a single fenced ```json block. Cycle number: {cycle}."
        )
        raw = call_conductor(system_prompt, user_message, conductor_model)
        parsed = extract_json_block(raw)
        parsed["cycle"] = cycle

    # Safety: refuse a destructive task regardless of source.
    nt = parsed.get("next_task", {}) or {}
    if nt.get("destructive"):
        sys.exit(
            "[bridge] conductor returned a destructive task — refusing to write it.\n"
            f"Raw: {raw}"
        )

    # Write outputs.
    write_next_task({**nt, "cycle": cycle})
    write_review(parsed.get("review", {}), parsed.get("summary", ""))
    status = {
        "cycle": cycle,
        "mode": mode,
        "conductor_model": conductor_model,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "verified": bool(parsed.get("verified", False)),
        "next_task_title": nt.get("title", ""),
        "next_task_model": nt.get("model", ""),
        "verifies_via": nt.get("verifies_via", ""),
    }
    write_status(status)

    history_payload = {
        **status,
        "goal": goal,
        "state": state,
        "parsed": parsed,
    }
    write_history(cycle, history_payload, raw)

    max_cycles = int(cfg("MAX_CYCLES", "10"))
    print(f"[bridge] cycle {cycle} complete ({mode}).")
    print(f"[bridge]   model : {conductor_model}")
    print(f"[bridge]   task  : {nt.get('title', '(none)')}")
    print(f"[bridge]   writes: out/next_task.md, out/review.md, out/status.json, history/cycle_{cycle:03d}.md")
    if cycle >= max_cycles:
        print(f"[bridge] MAX_CYCLES={max_cycles} reached — stopping loop.")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())