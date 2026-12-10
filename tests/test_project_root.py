"""The MCP server must find .env / reports / profiles from any working folder."""

from __future__ import annotations

from pathlib import Path

from hotelrate.apps.mcp import server
from hotelrate.config import Settings, _env_files, project_root

REPO = Path(__file__).resolve().parents[1]


def test_project_root_is_repo_checkout(monkeypatch):
    monkeypatch.delenv("HOTELRATE_HOME", raising=False)
    assert project_root() == REPO


def test_hotelrate_home_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("HOTELRATE_HOME", str(tmp_path))
    assert project_root() == tmp_path.resolve()


def test_env_files_project_first_cwd_last(monkeypatch):
    monkeypatch.delenv("HOTELRATE_HOME", raising=False)
    assert _env_files() == (str(REPO / ".env"), ".env")


def test_settings_read_project_env_from_other_folder(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text("DEFAULT_CURRENCY=IDR\nDEMO_MODE=false\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("DEFAULT_CURRENCY", raising=False)
    monkeypatch.delenv("DEMO_MODE", raising=False)
    monkeypatch.setenv("HOTELRATE_HOME", str(home))
    settings = Settings(_env_file=_env_files())
    assert settings.default_currency == "IDR"
    assert settings.demo_mode is False


def test_server_main_switches_to_project_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("HOTELRATE_HOME", str(tmp_path))
    monkeypatch.setenv("PLAYWRIGHT_NODEJS_PATH", "preset-by-user")
    monkeypatch.chdir(REPO)
    ran: dict = {}
    monkeypatch.setattr(server.mcp, "run", lambda **kw: ran.update(kw))
    server.main([])
    assert Path.cwd() == tmp_path.resolve()
    assert ran == {"transport": "stdio"}
    # A value the user set is kept.
    assert __import__("os").environ["PLAYWRIGHT_NODEJS_PATH"] == "preset-by-user"
