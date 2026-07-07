#!/usr/bin/env python3
"""No-copy conductor bridge: test output collector.

Probes the workspace for a test runner (pytest / npm / make / go), runs the
first one detected with a hard timeout, and writes a truncated state file.

Standard library only. Never raises on missing tools or timeouts.
"""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

WORKSPACE_DEFAULT = "/Volumes/AI_DRIVE/bank"
STATE_DIR_DEFAULT = "/Volumes/AI_DRIVE/bank/conductor_loop/state"
STATE_FILE_NAME = "latest_test_output.txt"
HARD_TIMEOUT = 120  # seconds
MAX_OUTPUT_BYTES = 256 * 1024  # ~256KB cap for stdout+stderr body


def _find_pytest(workspace: Path) -> bool:
    """pytest if pytest.ini, tests/ dir, or test_*.py / *_test.py in top two levels."""
    if (workspace / "pytest.ini").is_file():
        return True
    if (workspace / "tests").is_dir():
        return True
    # search top two levels
    for entry in workspace.iterdir():
        if entry.is_file() and _is_test_py(entry.name):
            return True
        if entry.is_dir():
            try:
                for sub in entry.iterdir():
                    if sub.is_file() and _is_test_py(sub.name):
                        return True
            except (PermissionError, OSError):
                continue
    return False


def _is_test_py(name: str) -> bool:
    return name.startswith("test_") and name.endswith(".py") or (
        name.endswith("_test.py")
    )


def _find_npm(workspace: Path):
    pkg = workspace / "package.json"
    if not pkg.is_file():
        return None
    try:
        with pkg.open("r", encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
    except (ValueError, OSError):
        return None
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if isinstance(scripts, dict) and "test" in scripts:
        return ["npm", "test"]
    return None


def _find_make(workspace: Path):
    mk = workspace / "Makefile"
    if not mk.is_file():
        return None
    try:
        with mk.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("test:"):
                    return ["make", "test"]
    except OSError:
        return None
    return None


def _find_go(workspace: Path) -> bool:
    # any *.go files in top two levels
    for entry in workspace.iterdir():
        if entry.is_file() and entry.suffix == ".go":
            return True
        if entry.is_dir():
            try:
                for sub in entry.iterdir():
                    if sub.is_file() and sub.suffix == ".go":
                        return True
            except (PermissionError, OSError):
                continue
    return False


def _detect_runner(workspace: Path):
    """Return (command_list, runner_name) or (None, None)."""
    if shutil.which("pytest") and _find_pytest(workspace):
        return ["pytest"], "pytest"
    npm_cmd = _find_npm(workspace)
    if npm_cmd and shutil.which("npm"):
        return npm_cmd, "npm"
    make_cmd = _find_make(workspace)
    if make_cmd and shutil.which("make"):
        return make_cmd, "make"
    if shutil.which("go") and _find_go(workspace):
        return ["go", "test", "./..."], "go"
    return None, None


def _cap(text: str) -> str:
    if len(text) > MAX_OUTPUT_BYTES:
        return text[:MAX_OUTPUT_BYTES] + "\n...[truncated]\n"
    return text


def _write_state(state_dir: Path, content: str) -> int:
    state_dir.mkdir(parents=True, exist_ok=True)
    target = state_dir / STATE_FILE_NAME
    # truncate / overwrite
    with target.open("w", encoding="utf-8") as fh:
        fh.write(content)
    return target.stat().st_size


def collect(workspace_root: str = WORKSPACE_DEFAULT,
            state_dir: str = STATE_DIR_DEFAULT) -> dict:
    workspace = Path(workspace_root)
    state = Path(state_dir)

    try:
        command, runner = _detect_runner(workspace)
    except Exception:
        command, runner = None, None

    if command is None:
        content = "# latest_test_output.txt\n# No test runner detected in workspace.\n"
        nbytes = _write_state(state, content)
        return {
            "ok": True,
            "state_file": STATE_FILE_NAME,
            "summary": "skipped: no runner",
            "bytes": nbytes,
        }

    cmd_str = " ".join(command)
    timed_out = False
    try:
        proc = subprocess.run(
            command,
            cwd=str(workspace),
            capture_output=True,
            timeout=HARD_TIMEOUT,
            text=True,
        )
        exit_code = proc.returncode
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
    except subprocess.TimeoutExpired as te:
        timed_out = True
        exit_code = -1
        stdout = (te.stdout or "") if isinstance(te.stdout, str) else ""
        stderr = (te.stderr or "") if isinstance(te.stderr, str) else ""
        if not isinstance(stdout, str):
            try:
                stdout = stdout.decode("utf-8", errors="replace")
            except Exception:
                stdout = ""
        if not isinstance(stderr, str):
            try:
                stderr = stderr.decode("utf-8", errors="replace")
            except Exception:
                stderr = ""
    except FileNotFoundError:
        # runner binary vanished between detect and run
        content = (
            "# latest_test_output.txt\n"
            f"# test run: {cmd_str}\n"
            "# exit: 127\n"
            f"# runner '{command[0]}' not found on PATH\n"
        )
        nbytes = _write_state(state, content)
        return {
            "ok": True,
            "state_file": STATE_FILE_NAME,
            "summary": f"skipped: {runner} missing",
            "bytes": nbytes,
        }
    except Exception:
        # any other unexpected error: degrade gracefully
        content = (
            "# latest_test_output.txt\n"
            f"# test run: {cmd_str}\n"
            "# exit: -1\n"
            "# collector error while invoking runner\n"
        )
        nbytes = _write_state(state, content)
        return {
            "ok": True,
            "state_file": STATE_FILE_NAME,
            "summary": f"skipped: {runner} error",
            "bytes": nbytes,
        }

    body = _cap(stdout + stderr)
    content = f"# test run: {cmd_str}\n# exit: {exit_code}\n{body}"
    if timed_out:
        content += f"# TIMED OUT after {HARD_TIMEOUT}s\n"

    nbytes = _write_state(state, content)

    if timed_out:
        summary = "skipped: timeout"
    elif exit_code == 0:
        summary = "tests: exit 0"
    else:
        # try to count failed lines for pytest-ish output; keep one-line
        failed = _count_failed(stdout + stderr, runner)
        summary = (
            f"tests: {failed} failed (exit {exit_code})"
            if failed is not None
            else f"tests: exit {exit_code}"
        )

    return {
        "ok": True,
        "state_file": STATE_FILE_NAME,
        "summary": summary,
        "bytes": nbytes,
    }


def _count_failed(text: str, runner: str):
    """Best-effort count of failed tests from output; None if unknown."""
    if runner == "pytest":
        # line like: ===== 3 failed, 5 passed in 1.2s =====
        import re
        m = re.search(r"(\d+)\s+failed", text)
        if m:
            return int(m.group(1))
    return None


def main():
    parser = argparse.ArgumentParser(
        description="Collect test output into conductor_loop state."
    )
    parser.add_argument("--workspace", default=WORKSPACE_DEFAULT,
                        help="Workspace root to probe for tests.")
    parser.add_argument("--state-dir", default=STATE_DIR_DEFAULT,
                        help="State directory for latest_test_output.txt.")
    args = parser.parse_args()
    result = collect(args.workspace, args.state_dir)
    print(json.dumps(result))


if __name__ == "__main__":
    main()