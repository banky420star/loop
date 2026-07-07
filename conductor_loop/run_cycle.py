#!/usr/bin/env python3
"""Cycle runner for the no-copy conductor bridge.

Ties the four read-only state collectors (logs, git-diff, test, browser) to
`bridge.py`. Per cycle: run every collector (errors caught per-collector so a
single failure never crashes the loop), print a one-line summary for each,
invoke bridge.py as a subprocess (dry-run by default; --live calls the real
conductor model), read out/status.json, and after the final cycle write
out/loop_summary.json.

Standard library only. Python 3.8+.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "out"
STATUS_FILE = OUT_DIR / "status.json"
SUMMARY_FILE = OUT_DIR / "loop_summary.json"

# Make the sibling `collectors` package importable as a namespace package.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collectors.logs_collector import collect as collect_logs  # noqa: E402
from collectors.gitdiff_collector import collect as collect_gitdiff  # noqa: E402
from collectors.test_collector import collect as collect_tests  # noqa: E402
from collectors.browser_collector import collect as collect_browser  # noqa: E402

COLLECTORS = [
    ("logs", collect_logs),
    ("gitdiff", collect_gitdiff),
    ("test", collect_tests),
    ("browser", collect_browser),
]


def run_collectors(cycle: int, workspace: str, state_dir: str) -> List[Dict[str, Any]]:
    """Run every collector, catching exceptions per-collector. Returns status list."""
    statuses: List[Dict[str, Any]] = []
    for name, fn in COLLECTORS:
        try:
            res = fn(workspace_root=workspace, state_dir=state_dir)
        except Exception as exc:  # never let one collector crash the loop
            res = {
                "ok": False,
                "state_file": "",
                "summary": f"error: collector raised {type(exc).__name__}: {exc}",
                "bytes": 0,
            }
        summary = res.get("summary", "")
        nbytes = int(res.get("bytes", 0) or 0)
        print(f"[cycle {cycle}] collector {name}: {summary} ({nbytes} bytes)")
        statuses.append({"name": name, "ok": bool(res.get("ok", False)), "summary": summary})
    return statuses


def run_bridge(dry_run: bool) -> int:
    """Invoke bridge.py as a subprocess. Returns its exit code."""
    cmd = [sys.executable, str(ROOT / "bridge.py")]
    if dry_run:
        cmd.append("--dry-run")
    proc = subprocess.run(cmd, cwd=str(ROOT))
    return proc.returncode


def read_status() -> Optional[Dict[str, Any]]:
    if not STATUS_FILE.exists():
        return None
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[run_cycle] could not read status.json: {exc}", file=sys.stderr)
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Conductor cycle runner.")
    parser.add_argument("--dry-run", action="store_true", help="Pass --dry-run to bridge.py (default behaviour).")
    parser.add_argument("--live", action="store_true", help="Call the real conductor model (no --dry-run passed).")
    parser.add_argument("--yes", action="store_true", help="Skip the live-mode confirmation prompt.")
    parser.add_argument("--cycles", type=int, default=1, help="Number of cycles to run (capped by MAX_CYCLES).")
    parser.add_argument("--workspace", default="/Volumes/AI_DRIVE/bank", help="Workspace root for collectors.")
    parser.add_argument("--state-dir", default=str(ROOT / "state"), help="State directory for collectors.")
    args = parser.parse_args()

    if args.live and args.dry_run:
        sys.exit("[run_cycle] --live and --dry-run are mutually exclusive.")

    live = args.live
    dry_run = not live
    if live and not args.yes:
        resp = input("Live mode will call the conductor model. Continue? [y/N] ")
        if resp.strip().lower() not in ("y", "yes"):
            print("[run_cycle] aborted by user.")
            return 1

    max_cycles = int(os.environ.get("MAX_CYCLES", "10"))
    cycles = max(1, min(args.cycles, max_cycles))

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    last_status: Optional[Dict[str, Any]] = None
    last_collector_statuses: List[Dict[str, Any]] = []
    ran = 0
    for cycle in range(1, cycles + 1):
        print(f"[run_cycle] === cycle {cycle}/{cycles} ({'live' if live else 'dry-run'}) ===")
        last_collector_statuses = run_collectors(cycle, args.workspace, args.state_dir)

        rc = run_bridge(dry_run)
        if rc != 0:
            print(f"[run_cycle] bridge exited with code {rc} — stopping loop.", file=sys.stderr)
            ran += 1
            break

        last_status = read_status()
        if last_status:
            print(
                f"[run_cycle] status: cycle {last_status.get('cycle', '?')} "
                f"verified={last_status.get('verified', '?')} "
                f"task={last_status.get('next_task_title', '')}"
            )
        else:
            print("[run_cycle] status: (no status.json written)")
        ran += 1

    summary = {
        "cycles_run": ran,
        "mode": "live" if live else "dry-run",
        "last_status": last_status,
        "collector_statuses": last_collector_statuses,
    }
    try:
        SUMMARY_FILE.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(f"[run_cycle] wrote {SUMMARY_FILE}")
    except OSError as exc:
        print(f"[run_cycle] could not write loop_summary.json: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())