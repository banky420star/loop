"""Browser/app state collector for the no-copy conductor bridge.

Describes (does NOT drive) browser-driven app state as markdown:
  - probes a set of localhost ports for an HTTP responder
  - finds the most recently modified screenshot candidate on disk
  - looks for playwright/selenium test artifacts

Standard library only. Never raises; missing tools / refused connections are
recorded as observations and the run still returns ok=true.
"""

from __future__ import annotations

import argparse
import os
import socket
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_WORKSPACE = "/Volumes/AI_DRIVE/bank"
DEFAULT_STATE_DIR = "/Volumes/AI_DRIVE/bank/conductor_loop/state"
STATE_FILENAME = "latest_browser_state.md"
SCREENSHOT_PATH_FILENAME = "latest_screenshot_path.txt"

PROBE_PORTS = (3000, 8000, 5173, 4200, 8080)
PROBE_TIMEOUT = 2.0


def _probe_port(port: int) -> dict:
    """Quick HTTP GET to http://localhost:<port> with a 2s socket timeout.

    Returns a dict describing the outcome. Never raises.
    """
    url = f"http://localhost:{port}/"
    result = {"port": port, "url": url, "status": None, "error": None}
    try:
        req = urllib.request.Request(url, method="GET")
        # urllib's default timeout is a socket-level timeout; pass it explicitly.
        with urllib.request.urlopen(req, timeout=PROBE_TIMEOUT) as resp:
            result["status"] = int(getattr(resp, "status", resp.getcode()))
    except urllib.error.HTTPError as e:
        # An HTTPError still means *something* is serving HTTP on that port.
        result["status"] = int(e.code)
        result["error"] = f"HTTPError {e.code}"
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        # Distinguish refused vs timed-out for nicer reporting.
        if isinstance(reason, socket.timeout):
            result["error"] = "timeout"
        elif isinstance(reason, ConnectionRefusedError):
            result["error"] = "refused"
        else:
            result["error"] = f"URLError: {reason}"
    except socket.timeout:
        result["error"] = "timeout"
    except ConnectionRefusedError:
        result["error"] = "refused"
    except Exception as e:  # pragma: no cover - defensive, never raise
        result["error"] = f"{type(e).__name__}: {e}"
    return result


def _format_mtime(mtime: float) -> str:
    try:
        return datetime.fromtimestamp(mtime, tz=timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S UTC"
        )
    except Exception:
        return str(mtime)


def _iter_pngs(root: Path, max_levels: int = 3):
    """Yield *.png paths under root up to `max_levels` deep. Never raises."""
    if not root.exists() or not root.is_dir():
        return
    try:
        # Walk manually so we can cap depth and skip permission errors silently.
        # Level 1 = root itself; we glob root/*.png first.
        for p in root.glob("*.png"):
            yield p
        for level in range(1, max_levels):
            for p in root.glob("/".join(["*"] * level) + "/*.png"):
                yield p
    except (PermissionError, OSError):
        return


def _collect_screenshots(workspace_root: Path) -> list:
    """Collect screenshot candidate paths with mtimes, newest first."""
    candidates = []  # list of (path, mtime)
    seen = set()

    # 1. Workspace PNGs (top 3 levels).
    for p in _iter_pngs(workspace_root, max_levels=3):
        try:
            if p.is_file():
                key = str(p.resolve())
                if key in seen:
                    continue
                seen.add(key)
                candidates.append((p, p.stat().st_mtime))
        except (PermissionError, OSError):
            continue

    # 2. ~/Screenshots
    home = Path(os.path.expanduser("~"))
    screenshots_dir = home / "Screenshots"
    for p in _iter_pngs(screenshots_dir, max_levels=2):
        try:
            if p.is_file():
                key = str(p.resolve())
                if key in seen:
                    continue
                seen.add(key)
                candidates.append((p, p.stat().st_mtime))
        except (PermissionError, OSError):
            continue

    # 3. /Volumes/AI_DRIVE PNGs (top 2 levels to keep it cheap)
    ai_drive = Path("/Volumes/AI_DRIVE")
    for p in _iter_pngs(ai_drive, max_levels=2):
        try:
            if p.is_file():
                key = str(p.resolve())
                if key in seen:
                    continue
                seen.add(key)
                candidates.append((p, p.stat().st_mtime))
        except (PermissionError, OSError):
            continue

    candidates.sort(key=lambda t: t[1], reverse=True)
    return candidates


def _collect_test_artifacts(workspace_root: Path) -> list:
    """Find playwright-report/, test-results/, *.har under workspace (top 3 levels)."""
    found = []
    if not workspace_root.exists() or not workspace_root.is_dir():
        return found

    patterns = ["playwright-report", "test-results", "*.har"]
    try:
        for level in range(0, 3):
            for pat in patterns:
                if "*" in pat:
                    if level == 0:
                        glob_pat = pat
                    else:
                        glob_pat = "/".join(["*"] * level) + "/" + pat
                    for p in workspace_root.glob(glob_pat):
                        try:
                            found.append((p, p.stat().st_mtime))
                        except (PermissionError, OSError):
                            continue
                else:
                    # Directory name pattern.
                    if level == 0:
                        p = workspace_root / pat
                    else:
                        p = workspace_root / "/".join(["*"] * level) / pat
                    if p.exists():
                        try:
                            found.append((p, p.stat().st_mtime))
                        except (PermissionError, OSError):
                            continue
    except (PermissionError, OSError):
        pass

    # Dedupe by resolved path, newest first.
    seen = set()
    deduped = []
    for p, m in sorted(found, key=lambda t: t[1], reverse=True):
        try:
            key = str(p.resolve())
        except (PermissionError, OSError):
            key = str(p)
        if key in seen:
            continue
        seen.add(key)
        deduped.append((p, m))
    return deduped


def collect(workspace_root: str = DEFAULT_WORKSPACE,
            state_dir: str = DEFAULT_STATE_DIR) -> dict:
    """Probe for a running browser-driven app and write a markdown state snapshot.

    Returns:
        {"ok": bool, "state_file": STATE_FILENAME, "summary": str, "bytes": int}
    """
    workspace = Path(workspace_root).expanduser()
    state = Path(state_dir).expanduser()

    # Ensure state dir exists.
    try:
        state.mkdir(parents=True, exist_ok=True)
    except OSError:
        # Fall back to a state dir next to this module if the configured one is unwritable.
        state = Path(__file__).resolve().parent.parent / "state"
        try:
            state.mkdir(parents=True, exist_ok=True)
        except OSError:
            state = Path.cwd() / "state"
            try:
                state.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

    # 1. Probe endpoints.
    probe_results = [_probe_port(p) for p in PROBE_PORTS]
    responding = [r for r in probe_results if r["status"] is not None]

    # 2. Screenshots.
    screenshots = _collect_screenshots(workspace)
    most_recent_screenshot = screenshots[0] if screenshots else None

    # 3. Test artifacts.
    artifacts = _collect_test_artifacts(workspace)

    # ---- Build markdown ----
    lines = []
    lines.append("# latest_browser_state.md")
    lines.append("")
    lines.append("## Detected endpoints")
    if probe_results:
        for r in probe_results:
            if r["status"] is not None:
                lines.append(
                    f"- port {r['port']} ({r['url']}) -> HTTP {r['status']}"
                    + (f" [{r['error']}]" if r["error"] else "")
                )
            else:
                lines.append(
                    f"- port {r['port']} ({r['url']}) -> no response ({r['error'] or 'unknown'})"
                )
    else:
        lines.append("- no ports probed")
    lines.append("")

    lines.append("## Screenshot candidates")
    if screenshots:
        for p, m in screenshots[:20]:
            try:
                abspath = str(p.resolve())
            except (PermissionError, OSError):
                abspath = str(p)
            lines.append(f"- {abspath} (mtime {_format_mtime(m)})")
        if len(screenshots) > 20:
            lines.append(f"- ... and {len(screenshots) - 20} more")
    else:
        lines.append("- none found")
    lines.append("")

    lines.append("## Browser-test artifacts")
    if artifacts:
        for p, m in artifacts[:20]:
            try:
                abspath = str(p.resolve())
            except (PermissionError, OSError):
                abspath = str(p)
            kind = "dir" if p.is_dir() else ("har" if str(p).endswith(".har") else "path")
            lines.append(f"- {abspath} ({kind}, mtime {_format_mtime(m)})")
        if len(artifacts) > 20:
            lines.append(f"- ... and {len(artifacts) - 20} more")
    else:
        lines.append("- none found (no playwright-report/, test-results/, or *.har)")
    lines.append("")

    lines.append("## Notes")
    if responding:
        ports = ", ".join(str(r["port"]) for r in responding)
        lines.append(
            f"- {len(responding)} endpoint(s) responded: {ports}. "
            "A browser-driven app may be live on one of these ports."
        )
    else:
        lines.append(
            "- No HTTP responder detected on probed localhost ports "
            f"({', '.join(str(p) for p in PROBE_PORTS)}). App not running or served elsewhere."
        )
    if most_recent_screenshot:
        try:
            abspath = str(most_recent_screenshot[0].resolve())
        except (PermissionError, OSError):
            abspath = str(most_recent_screenshot[0])
        lines.append(
            f"- Most recent screenshot: {abspath} "
            f"(mtime {_format_mtime(most_recent_screenshot[1])})"
        )
    else:
        lines.append("- No screenshot candidate located on disk.")
    if artifacts:
        lines.append(
            f"- {len(artifacts)} browser-test artifact(s) located; "
            "review for playwright/selenium run evidence."
        )
    lines.append(
        f"- Probed at {_format_mtime(time.time())}; workspace_root={workspace}; state_dir={state}"
    )
    lines.append("")

    markdown = "\n".join(lines)

    # ---- Write state file (truncate/overwrite) ----
    state_file_path = state / STATE_FILENAME
    screenshot_path_file = state / SCREENSHOT_PATH_FILENAME
    bytes_written = 0
    try:
        state_file_path.write_text(markdown, encoding="utf-8")
        bytes_written = state_file_path.stat().st_size
    except OSError as e:
        # Last-ditch fallback: cwd.
        try:
            fallback = Path.cwd() / STATE_FILENAME
            fallback.write_text(markdown, encoding="utf-8")
            bytes_written = fallback.stat().st_size
            state_file_path = fallback
        except OSError:
            bytes_written = 0

    # ---- Write screenshot path companion file ----
    try:
        if most_recent_screenshot:
            try:
                abspath = str(most_recent_screenshot[0].resolve())
            except (PermissionError, OSError):
                abspath = str(most_recent_screenshot[0])
            screenshot_path_file.write_text(abspath + "\n", encoding="utf-8")
        else:
            screenshot_path_file.write_text("# no screenshot available\n", encoding="utf-8")
    except OSError:
        pass

    # ---- Summary ----
    if responding:
        summary = f"responding: {', '.join(str(r['port']) for r in responding)}; "
    else:
        summary = "no live endpoint; "
    summary += f"{len(screenshots)} screenshot(s), {len(artifacts)} artifact(s)"

    return {
        "ok": True,
        "state_file": STATE_FILENAME,
        "summary": summary,
        "bytes": bytes_written,
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Collect browser/app state as markdown for the conductor bridge."
    )
    p.add_argument(
        "--workspace",
        default=DEFAULT_WORKSPACE,
        help=f"Workspace root (default: {DEFAULT_WORKSPACE})",
    )
    p.add_argument(
        "--state-dir",
        default=DEFAULT_STATE_DIR,
        help=f"State output directory (default: {DEFAULT_STATE_DIR})",
    )
    return p


def main(argv=None) -> int:
    args = _build_arg_parser().parse_args(argv)
    result = collect(workspace_root=args.workspace, state_dir=args.state_dir)
    print(
        f"ok={result['ok']} state_file={result['state_file']} "
        f"bytes={result['bytes']} summary={result['summary']}"
    )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())