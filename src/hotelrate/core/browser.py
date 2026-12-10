"""Browser channel helpers shared by collectors, CLI checks, and warmup scripts.

Playwright drives Chromium-family browsers through ``pw.chromium``. The
``channel`` launch option selects which build:

- ``chromium`` (or empty): the Playwright-managed binary from ``playwright install chromium``
- ``msedge`` / ``msedge-beta`` / ...: the system Microsoft Edge install
- ``chrome`` / ``chrome-beta`` / ...: the system Google Chrome install

The channel comes from ``PLAYWRIGHT_BROWSER_CHANNEL`` (default ``msedge``).
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

DEFAULT_BROWSER_CHANNEL = "msedge"
BUNDLED_CHANNEL = "chromium"

_LABELS: dict[str, str] = {
    "chromium": "Chromium (Playwright)",
    "msedge": "Microsoft Edge",
    "msedge-beta": "Microsoft Edge Beta",
    "msedge-dev": "Microsoft Edge Dev",
    "msedge-canary": "Microsoft Edge Canary",
    "chrome": "Google Chrome",
    "chrome-beta": "Google Chrome Beta",
    "chrome-dev": "Google Chrome Dev",
    "chrome-canary": "Google Chrome Canary",
}

# Folder names under Program Files / LocalAppData (Windows) for each channel.
_WINDOWS_DIRS: dict[str, tuple[str, str]] = {
    "msedge": ("Microsoft/Edge", "msedge.exe"),
    "msedge-beta": ("Microsoft/Edge Beta", "msedge.exe"),
    "msedge-dev": ("Microsoft/Edge Dev", "msedge.exe"),
    "msedge-canary": ("Microsoft/Edge SxS", "msedge.exe"),
    "chrome": ("Google/Chrome", "chrome.exe"),
    "chrome-beta": ("Google/Chrome Beta", "chrome.exe"),
    "chrome-dev": ("Google/Chrome Dev", "chrome.exe"),
    "chrome-canary": ("Google/Chrome SxS", "chrome.exe"),
}

_MAC_APPS: dict[str, str] = {
    "msedge": "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "msedge-beta": "Microsoft Edge Beta.app/Contents/MacOS/Microsoft Edge Beta",
    "msedge-dev": "Microsoft Edge Dev.app/Contents/MacOS/Microsoft Edge Dev",
    "msedge-canary": "Microsoft Edge Canary.app/Contents/MacOS/Microsoft Edge Canary",
    "chrome": "Google Chrome.app/Contents/MacOS/Google Chrome",
    "chrome-beta": "Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta",
    "chrome-dev": "Google Chrome Dev.app/Contents/MacOS/Google Chrome Dev",
    "chrome-canary": "Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
}

_LINUX_PATHS: dict[str, tuple[str, ...]] = {
    "msedge": ("/opt/microsoft/msedge/msedge", "microsoft-edge-stable", "microsoft-edge"),
    "msedge-beta": ("/opt/microsoft/msedge-beta/msedge", "microsoft-edge-beta"),
    "msedge-dev": ("/opt/microsoft/msedge-dev/msedge", "microsoft-edge-dev"),
    "chrome": ("/opt/google/chrome/chrome", "google-chrome-stable", "google-chrome"),
    "chrome-beta": ("/opt/google/chrome-beta/chrome", "google-chrome-beta"),
    "chrome-dev": ("/opt/google/chrome-unstable/chrome", "google-chrome-unstable"),
}


def normalize_channel(raw: str | None) -> str:
    """Lower-case channel name; empty means the bundled Playwright Chromium."""
    value = (raw or "").strip().lower()
    return value or BUNDLED_CHANNEL


def is_bundled_channel(raw: str | None) -> bool:
    return normalize_channel(raw) == BUNDLED_CHANNEL


def launch_channel_kwargs(raw: str | None) -> dict[str, str]:
    """``{"channel": ...}`` for ``pw.chromium.launch*``, or ``{}`` for bundled Chromium."""
    channel = normalize_channel(raw)
    if channel == BUNDLED_CHANNEL:
        return {}
    return {"channel": channel}


def browser_label(raw: str | None) -> str:
    channel = normalize_channel(raw)
    return _LABELS.get(channel, f"channel={channel}")


def is_known_system_channel(raw: str | None) -> bool:
    channel = normalize_channel(raw)
    return channel != BUNDLED_CHANNEL and channel in _LABELS


def find_system_browser(raw: str | None) -> Path | None:
    """Best-effort lookup of an installed Edge/Chrome executable for *raw* channel."""
    channel = normalize_channel(raw)
    for candidate in _candidate_paths(channel):
        if candidate.is_file():
            return candidate
    return None


def _candidate_paths(channel: str) -> list[Path]:
    paths: list[Path] = []
    if sys.platform.startswith("win"):
        entry = _WINDOWS_DIRS.get(channel)
        if entry:
            folder, exe = entry
            for env_name in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
                base = os.environ.get(env_name)
                if base:
                    paths.append(Path(base) / folder / "Application" / exe)
    elif sys.platform == "darwin":
        rel = _MAC_APPS.get(channel)
        if rel:
            paths.append(Path("/Applications") / rel)
            paths.append(Path.home() / "Applications" / rel)
    else:
        for item in _LINUX_PATHS.get(channel, ()):
            if item.startswith("/"):
                paths.append(Path(item))
            else:
                found = shutil.which(item)
                if found:
                    paths.append(Path(found))
    return paths


def persistent_platforms(raw: str | None) -> set[str]:
    """Parse BROWSER_PERSISTENT_PLATFORMS ("traveloka, tiket") into a set of platform ids."""
    return {item.strip().lower() for item in (raw or "").split(",") if item.strip()}


def uses_saved_profile(*, private_mode: bool, persistent: str | None, platform: str) -> bool:
    """True if ``platform`` should reuse its saved browser profile in .playwright/.

    With private mode on, only platforms listed in ``persistent`` keep a profile;
    every other crawl runs in a fresh, incognito-like context.
    """
    if not private_mode:
        return True
    return platform.strip().lower() in persistent_platforms(persistent)


# Platforms whose collectors run the browser exactly as installed (no
# "--disable-blink-features=AutomationControlled"). Their warmup window must use
# the same setup, so the bot-check cookies saved there stay valid for the crawler.
PLAIN_LAUNCH_PLATFORMS = frozenset({"traveloka", "tiket"})


def warmup_launch_args(platform: str) -> list[str]:
    """Extra Chromium args for a platform's login/verification window."""
    if platform.strip().lower() in PLAIN_LAUNCH_PLATFORMS:
        return []
    return ["--disable-blink-features=AutomationControlled"]
