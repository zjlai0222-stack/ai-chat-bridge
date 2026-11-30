"""Start Chrome for the bridge when the extension is not connected.

Scope on purpose: only starts the Chrome process (Windows).  It never signs in,
never touches passwords or cookies, and never launches a second Chrome when one
is already running (a running Chrome without a connected extension means the
extension is disabled or not loaded; starting another window cannot fix that).

Environment:
  AICB_AUTO_LAUNCH_CHROME=0   turn this off (default: on)
  AICB_CHROME_PATH            full path to chrome.exe if it is not in a standard place
  AICB_CHROME_PROFILE         Chrome profile folder name, e.g. "Default" or "Profile 1".
                              Unset = Chrome's own choice, which is the last used profile.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

LAUNCH_COOLDOWN_SEC = 60.0
CONNECT_WAIT_SEC = 30.0

_lock = threading.Lock()
_last_launch = 0.0


def enabled(env=os.environ) -> bool:
    return env.get("AICB_AUTO_LAUNCH_CHROME", "1") != "0"


def find_chrome(env=os.environ, exists=os.path.exists) -> str | None:
    explicit = env.get("AICB_CHROME_PATH")
    if explicit:
        return explicit if exists(explicit) else None
    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = env.get(var)
        if base:
            path = os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")
            if exists(path):
                return path
    return None


def chrome_running(run=subprocess.run) -> bool | None:
    """True / False, or None when it cannot be told (then launching is still harmless)."""
    try:
        out = run(["tasklist", "/FI", "IMAGENAME eq chrome.exe", "/NH"],
                  capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return "chrome.exe" in (out or "").lower()


def launch_args(path: str, env=os.environ) -> list[str]:
    args = [path]
    profile = env.get("AICB_CHROME_PROFILE")
    if profile:
        args.append(f"--profile-directory={profile}")
    return args


def _fail(action: str, error: str) -> dict:
    return {"ok": False, "action": action, "error": error}


def ensure_chrome(is_connected, *, env=os.environ, now=time.time, sleep=time.sleep,
                  popen=subprocess.Popen, running=chrome_running, exists=os.path.exists,
                  platform=sys.platform) -> dict:
    """Make sure the extension is connected, starting Chrome at most once if needed."""
    global _last_launch
    if is_connected():
        return {"ok": True, "action": "already-connected"}
    if not enabled(env):
        return _fail("disabled", "extension not connected (auto launch of Chrome is turned off)")
    if not platform.startswith("win"):
        return _fail("unsupported", "extension not connected (auto launch of Chrome is Windows only)")
    with _lock:
        if is_connected():
            return {"ok": True, "action": "already-connected"}
        if running() is True:
            return _fail("chrome-running",
                         "Chrome is running but the AI Chat Bridge extension is not connected "
                         "(extension disabled or not loaded); not starting another Chrome")
        if now() - _last_launch < LAUNCH_COOLDOWN_SEC:
            return _fail("cooldown", "Chrome was started moments ago and the extension has not connected yet")
        path = find_chrome(env, exists)
        if not path:
            return _fail("no-chrome", "chrome.exe not found; set AICB_CHROME_PATH")
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            popen(launch_args(path, env), close_fds=True, creationflags=flags)
        except OSError as exc:
            return _fail("launch-failed", f"could not start Chrome: {exc}")
        _last_launch = now()
        deadline = now() + CONNECT_WAIT_SEC
        while now() < deadline:
            if is_connected():
                return {"ok": True, "action": "launched"}
            sleep(1.0)
        return _fail("connect-timeout",
                     f"started Chrome but the extension did not connect within {int(CONNECT_WAIT_SEC)}s "
                     "(not signed in to the right profile, or extension disabled)")
