from __future__ import annotations

import base64
import json

from conftest import make_session

from binance_chat_api import cli
from binance_chat_api.config import Settings
from binance_chat_api.cookie_file import NetscapeCookieStore


def _copy_as_fetch() -> str:
    device_info = base64.b64encode(
        json.dumps({"user_agent": "Mozilla/5.0 Test Chrome/150.0.0.0"}).encode()
    ).decode()
    options = {
        "headers": {
            "bnc-uuid": "uuid-value",
            "clienttype": "web",
            "csrftoken": "csrf-value",
            "device-info": device_info,
            "fvideo-id": "f" * 40,
            "fvideo-token": "fvideo-value",
            "lang": "zh-CN",
            "x-passthrough-token": "",
        },
        "method": "POST",
        "credentials": "include",
    }
    return (
        "fetch("
        + json.dumps("https://www.binance.com/bapi/c2c/v2/private/c2c/chat/mark-message-read")
        + ", "
        + json.dumps(options)
        + ");"
    )


def test_import_fetch_cli_updates_same_cookie_file(tmp_path, capsys):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".binance.com\tTRUE\t/\tTRUE\t4102444800\tcsrftoken\tcsrf-value\n"
        ".binance.com\tTRUE\t/\tTRUE\t4102444800\tsession\tsession-value\n",
        encoding="utf-8",
    )
    fetch_file = tmp_path / "request.txt"
    fetch_file.write_text(_copy_as_fetch(), encoding="utf-8")

    cli.main(
        [
            "session",
            "import-fetch",
            "--cookie-file",
            str(cookie_file),
            "--file",
            str(fetch_file),
        ]
    )

    output = json.loads(capsys.readouterr().out)
    assert output["saved"] == str(cookie_file.resolve())
    assert "fvideo-token" in output["header_names"]
    loaded = NetscapeCookieStore(cookie_file).load_session()
    assert loaded.headers["csrftoken"] == "csrf-value"


def test_serve_cookie_file_is_forwarded_to_uvicorn_settings(tmp_path, monkeypatch):
    cookie_file = tmp_path / "cookies.txt"
    observed: dict[str, object] = {}

    def fake_run(target, **options):
        observed["target"] = target
        observed.update(options)

    monkeypatch.setattr(cli.uvicorn, "run", fake_run)
    monkeypatch.delenv("BINANCE_CHAT_COOKIE_FILE", raising=False)

    cli.main(["serve", "--cookie-file", str(cookie_file)])

    assert observed["target"] == "binance_chat_api.app:app"
    assert observed["host"] == "127.0.0.1"
    assert cli.os.environ["BINANCE_CHAT_COOKIE_FILE"] == str(cookie_file.resolve())


def test_setup_accepts_cookie_path_once_and_persists_it(tmp_path, monkeypatch, capsys):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("placeholder", encoding="utf-8")
    prepared = make_session()

    async def fake_prepare(*_, **__):
        return prepared

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BINANCE_CHAT_COOKIE_FILE", raising=False)
    monkeypatch.setattr(cli, "_prepare_cookie_store", fake_prepare)

    cli.main(["setup", str(cookie_file)])

    output = json.loads(capsys.readouterr().out)
    assert output["configured"] is True
    assert output["next_command"] == "binance-chat start"
    assert output["cookie_file"] == str(cookie_file.resolve())
    settings = Settings(_env_file=tmp_path / ".env")
    assert settings.cookie_file == cookie_file.resolve()


def test_start_with_cookie_performs_setup_and_launches_server(tmp_path, monkeypatch, capsys):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("placeholder", encoding="utf-8")
    observed: dict[str, object] = {}

    async def fake_prepare(*_, **__):
        return make_session()

    def fake_run(target, **options):
        observed["target"] = target
        observed.update(options)

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BINANCE_CHAT_COOKIE_FILE", raising=False)
    monkeypatch.setattr(cli, "_prepare_cookie_store", fake_prepare)
    monkeypatch.setattr(cli.uvicorn, "run", fake_run)

    cli.main(["start", str(cookie_file)])

    output = json.loads(capsys.readouterr().out)
    assert output["configured"] is True
    assert observed["target"] == "binance_chat_api.app:app"
    assert observed["host"] == "127.0.0.1"
    assert cli.os.environ["BINANCE_CHAT_COOKIE_FILE"] == str(cookie_file.resolve())
