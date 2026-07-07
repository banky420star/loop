#!/usr/bin/env python3
"""No-copy conductor bridge: log collector.

Read-only collector that scans the workspace for common log files and writes
the tail of the most-recently-modified one into state/latest_logs.txt.

Standard library only. Never raises; on missing tools/logs it writes a clear
note and returns ok=True with a "skipped: <reason>" summary.
"""

import argparse
import json
import os
from pathlib import Path

# Patterns to search for log output across the workspace.
# Relative patterns are globbed against the workspace root.
LOG_GLOBS = [
    "**/*.log",
    "logs/*.log",
    "*.log",
    "conductor_loop/out/*.log",
    "conductor_loop/*.log",
    "nohup.out",
    "*.out",
    "conductor_loop/out/*.out",
    "conductor_loop/*.out",
]

TAIL_LINES = 200
MAX_BYTES = 64 * 1024  # ~64KB cap on the tail content.

# If more than this fraction of sampled bytes are non-text (control chars
# excluding common whitespace), treat the file as binary and skip it.
BINARY_THRESHOLD = 0.30
BINARY_SAMPLE_BYTES = 4096


def _find_log_files(workspace_root: Path):
    """Return a list of Path objects for log files found, sorted by mtime desc."""
    seen = set()
    found = []
    for pattern in LOG_GLOBS:
        try:
            for p in workspace_root.glob(pattern):
                if p in seen:
                    continue
                if not p.is_file():
                    continue
                # Skip the state file we write to, if it happens to match.
                if p.name == "latest_logs.txt":
                    continue
                seen.add(p)
                found.append(p)
        except (OSError, PermissionError):
            # Glob errors must not crash the collector.
            continue
    # Sort by modification time, most recent first.
    found.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    return found


def _is_binary(path: Path, sample_bytes: int = BINARY_SAMPLE_BYTES) -> bool:
    """Heuristic: sample the file and flag it as binary if too many non-text
    bytes are present. Common whitespace (\\t\\n\\r) is treated as text.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return True
    if size == 0:
        return False
    try:
        with path.open("rb") as fh:
            sample = fh.read(min(size, sample_bytes))
    except (OSError, PermissionError):
        return True
    if not sample:
        return False
    # NUL byte is a strong binary signal.
    if b"\x00" in sample:
        return True
    non_text = 0
    for b in sample:
        if b in (9, 10, 13):  # tab, lf, cr
            continue
        if b < 32 or b == 127:
            non_text += 1
    return (non_text / len(sample)) > BINARY_THRESHOLD


def _read_tail(path: Path, max_lines: int = TAIL_LINES, max_bytes: int = MAX_BYTES):
    """Read the last ~max_lines (capped at max_bytes) of a file as text."""
    try:
        size = path.stat().st_size
    except OSError:
        return ""

    # Read the trailing chunk, at most max_bytes.
    read_bytes = min(size, max_bytes)
    try:
        with path.open("rb") as fh:
            if read_bytes < size:
                fh.seek(-read_bytes, os.SEEK_END)
            data = fh.read()
    except (OSError, PermissionError):
        return ""

    # Decode defensively; logs are usually utf-8 but be tolerant.
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1", errors="replace")

    # If we sliced into the middle of a line at the front, drop the partial line.
    if read_bytes < size and "\n" in text:
        text = text.split("\n", 1)[1]

    lines = text.splitlines()
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    return "\n".join(lines)


def collect(workspace_root: str = "/Volumes/AI_DRIVE/bank",
            state_dir: str = "/Volumes/AI_DRIVE/bank/conductor_loop/state") -> dict:
    """Collect recent log output into state/latest_logs.txt.

    Returns a dict: {"ok": bool, "state_file": "latest_logs.txt",
                     "summary": "<one line>", "bytes": <int>}.
    """
    ws = Path(workspace_root)
    sd = Path(state_dir)

    # Best-effort directory creation. State dir should already exist.
    try:
        sd.mkdir(parents=True, exist_ok=True)
    except (OSError, PermissionError):
        # If we cannot create the state dir, we cannot write state.
        return {
            "ok": False,
            "state_file": "latest_logs.txt",
            "summary": "error: could not create state dir",
            "bytes": 0,
        }

    state_file = sd / "latest_logs.txt"
    state_file_name = "latest_logs.txt"

    log_files = _find_log_files(ws)

    if not log_files:
        note = (
            "# latest_logs.txt\n"
            "# No log files found in workspace. "
            "Populated on next cycle with real logs.\n"
        )
        try:
            state_file.write_text(note, encoding="utf-8")
        except (OSError, PermissionError) as exc:
            return {
                "ok": False,
                "state_file": state_file_name,
                "summary": f"error: could not write state file: {exc}",
                "bytes": 0,
            }
        return {
            "ok": True,
            "state_file": state_file_name,
            "summary": "skipped: no log files found in workspace",
            "bytes": len(note.encode("utf-8")),
        }

    # Most recently modified file is the preferred source, but skip files
    # that look binary (e.g. LevelDB .log blobs) in favour of real text logs.
    chosen = None
    for cand in log_files:
        if not _is_binary(cand):
            chosen = cand
            break
    if chosen is None:
        # All candidates look binary; pick the newest so the header documents
        # what was found, but mark the body as unreadable.
        chosen = log_files[0]
        all_binary = True
    else:
        all_binary = False

    try:
        rel = chosen.relative_to(ws)
    except ValueError:
        rel = chosen

    candidates_lines = []
    for p in log_files:
        try:
            rp = p.relative_to(ws)
        except ValueError:
            rp = p
        try:
            mtime = int(p.stat().st_mtime)
        except OSError:
            mtime = 0
        candidates_lines.append(f"#   - {rp} (mtime {mtime})")

    tail = _read_tail(chosen) if not all_binary else ""
    header = (
        f"# logs source: {rel} (tail {TAIL_LINES} lines)\n"
        f"# candidates ({len(log_files)}):\n"
        + "\n".join(candidates_lines)
        + "\n"
    )

    if tail:
        content = header + tail + "\n"
        summary = f"collected tail of {rel} ({len(tail.encode('utf-8'))} bytes)"
    elif all_binary:
        content = header + (
            "# (chosen log file appears binary; skipped text dump. "
            "All candidates look binary.)\n"
        )
        summary = f"skipped: {rel} binary; no text log candidates"
    else:
        # File exists but could not be read or is empty.
        content = header + "# (log file present but empty or unreadable)\n"
        summary = f"skipped: {rel} empty or unreadable"

    try:
        state_file.write_text(content, encoding="utf-8")
    except (OSError, PermissionError) as exc:
        return {
            "ok": False,
            "state_file": state_file_name,
            "summary": f"error: could not write state file: {exc}",
            "bytes": 0,
        }

    return {
        "ok": True,
        "state_file": state_file_name,
        "summary": summary,
        "bytes": len(content.encode("utf-8")),
    }


def _main():
    parser = argparse.ArgumentParser(
        description="Collect recent log output into state/latest_logs.txt."
    )
    parser.add_argument(
        "--workspace",
        default="/Volumes/AI_DRIVE/bank",
        help="Workspace root to scan for logs.",
    )
    parser.add_argument(
        "--state-dir",
        default="/Volumes/AI_DRIVE/bank/conductor_loop/state",
        help="State directory where latest_logs.txt is written.",
    )
    args = parser.parse_args()

    result = collect(workspace_root=args.workspace, state_dir=args.state_dir)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    _main()