from __future__ import annotations

import os
import stat

from binance_chat_api.config import Settings, save_cookie_file_setting


def test_save_cookie_file_setting_preserves_env_and_removes_duplicates(tmp_path, monkeypatch):
    cookie_file = tmp_path / "登录 cookies.txt"
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BINANCE_CHAT_API_KEY=keep-this-value\n"  # pragma: allowlist secret
        "BINANCE_CHAT_COOKIE_FILE=/old/one.txt\n"
        "export BINANCE_CHAT_COOKIE_FILE=/old/two.txt\n",
        encoding="utf-8",
    )
    if os.name == "posix":
        os.chmod(env_file, 0o644)
    monkeypatch.delenv("BINANCE_CHAT_COOKIE_FILE", raising=False)

    saved = save_cookie_file_setting(cookie_file, env_file=env_file)

    text = env_file.read_text(encoding="utf-8")
    assert saved == env_file.resolve()
    assert "BINANCE_CHAT_API_KEY=keep-this-value" in text
    assert text.count("BINANCE_CHAT_COOKIE_FILE=") == 1
    assert "/old/" not in text
    settings = Settings(_env_file=env_file)
    assert settings.cookie_file == cookie_file.resolve()
    if os.name == "posix":
        assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_agent_endpoint_settings_read_api_url_and_host_port(monkeypatch):
    monkeypatch.setenv("BINANCE_CHAT_API_URL", "http://127.0.0.1:9000")
    monkeypatch.setenv("BINANCE_CHAT_HOST_PORT", "9000")

    settings = Settings(_env_file=None)

    assert settings.api_url == "http://127.0.0.1:9000"
    assert settings.host_port == 9000
    assert Settings.model_fields["host_port"].default == 8102
