#!/usr/bin/env python3
"""Desktop notifications for new messages.

Modeled on herdr's notification config (https://herdr.dev/docs/configuration/#notifications):
notify only for *background* attention events — never for the thread the user is
currently looking at. Delivery modes cycle off → system → bell.

macOS: prefers `terminal-notifier`, falls back to `/usr/bin/osascript`.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import time

MODES = ["system", "bell", "off"]
_MIN_INTERVAL_S = 3.0  # throttle: at most one notification per this window


class Notifier:
    def __init__(self, mode: str = "system") -> None:
        self.mode = mode if mode in MODES else "system"
        self._last = 0.0
        self._terminal_notifier = shutil.which("terminal-notifier")
        self._osascript = "/usr/bin/osascript" if sys.platform == "darwin" else None

    def cycle(self) -> str:
        self.mode = MODES[(MODES.index(self.mode) + 1) % len(MODES)]
        return self.mode

    def notify(self, title: str, body: str) -> None:
        if self.mode == "off":
            return
        now = time.monotonic()
        if now - self._last < _MIN_INTERVAL_S:
            return
        self._last = now
        if self.mode == "bell":
            try:
                sys.stdout.write("\a")
                sys.stdout.flush()
            except Exception:
                pass
            return
        # mode == "system"
        try:
            if self._terminal_notifier:
                subprocess.Popen(
                    [self._terminal_notifier, "-title", title, "-message", body,
                     "-group", "teamplus-tui"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            elif self._osascript:
                script = (f'display notification {_q(body)} '
                          f'with title {_q(title)}')
                subprocess.Popen(
                    [self._osascript, "-e", script],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
        except Exception:
            pass  # notifications are best-effort


def _q(s: str) -> str:
    """Quote a string for AppleScript (double-quoted, escape backslash/quote)."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"')[:180] + '"'
