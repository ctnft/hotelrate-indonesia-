from pathlib import Path

import pytest

from hotelrate.core import browser
from hotelrate.core.browser import (
    browser_label,
    find_system_browser,
    is_bundled_channel,
    launch_channel_kwargs,
    normalize_channel,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("", "chromium"), (None, "chromium"), (" MSEdge ", "msedge"), ("chrome", "chrome")],
)
def test_normalize_channel(raw, expected):
    assert normalize_channel(raw) == expected


def test_launch_kwargs_bundled_has_no_channel():
    assert launch_channel_kwargs("chromium") == {}
    assert launch_channel_kwargs("") == {}
    assert is_bundled_channel("")


def test_launch_kwargs_system_channel():
    assert launch_channel_kwargs("msedge") == {"channel": "msedge"}
    assert launch_channel_kwargs("Chrome") == {"channel": "chrome"}


def test_browser_label():
    assert browser_label("msedge") == "Microsoft Edge"
    assert browser_label("chrome") == "Google Chrome"
    assert browser_label("weird") == "channel=weird"


def test_find_system_browser_windows(monkeypatch, tmp_path):
    exe = tmp_path / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    monkeypatch.setattr(browser.sys, "platform", "win32")
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path))
    monkeypatch.delenv("PROGRAMFILES", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert find_system_browser("msedge") == Path(exe)


def test_find_system_browser_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(browser.sys, "platform", "win32")
    for name in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(tmp_path))
    assert find_system_browser("msedge") is None
    assert find_system_browser("chromium") is None
