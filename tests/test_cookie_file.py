from __future__ import annotations

import os
import stat

import pytest

from binance_chat_api.cookie_file import (
    NetscapeCookieStore,
    from_playwright_cookies,
    parse_netscape_cookie_text,
    to_playwright_cookies,
)
from binance_chat_api.exceptions import SessionSecurityError
from binance_chat_api.session import BinanceSession, CookieEntry


def _complete_session() -> BinanceSession:
    return BinanceSession(
        uid=123,
        headers={
            "bnc-uuid": "uuid-value",
            "clienttype": "web",
            "csrftoken": "csrf-value",
            "device-info": "device-value",
            "fvideo-id": "f" * 40,
            "fvideo-token": "fvideo-value",
            "lang": "zh-CN",
            "x-passthrough-token": "",
        },
        cookies=[
            CookieEntry(
                name="csrftoken",
                value="csrf-value",
                http_only=True,
                same_site="Lax",
            ),
            CookieEntry(name="session", value="session-value"),
        ],
    )


def test_reads_standard_netscape_file_and_repairs_permissions(tmp_path):
    path = tmp_path / "www.binance.com_cookies.txt"
    path.write_text(
        "# Netscape HTTP Cookie File\n"
        "#HttpOnly_.binance.com\tTRUE\t/\tTRUE\t4102444800\tcsrftoken\tcsrf-value\n"
        ".binance.com\tTRUE\t/\tTRUE\t4102444800\tsession\tsession-value\n",
        encoding="utf-8",
    )
    if os.name == "posix":
        os.chmod(path, 0o644)

    cookies = NetscapeCookieStore(path).load_cookies()

    assert [cookie.name for cookie in cookies] == ["csrftoken", "session"]
    assert cookies[0].http_only is True
    assert cookies[0].include_subdomains is True
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_parses_uploaded_cookie_text_without_persisting_metadata():
    cookies = parse_netscape_cookie_text(
        "# Netscape HTTP Cookie File\n.binance.com\tTRUE\t/\tTRUE\t4102444800\tsession\tsecret\n"
    )

    assert len(cookies) == 1
    assert cookies[0].name == "session"
    assert cookies[0].value == "secret"


def test_saving_cookie_file_does_not_change_existing_parent_permissions(tmp_path):
    shared_directory = tmp_path / "shared"
    shared_directory.mkdir(mode=0o755)
    if os.name == "posix":
        os.chmod(shared_directory, 0o755)

    NetscapeCookieStore(shared_directory / "cookies.txt").save_cookies(
        [CookieEntry(name="session", value="secret")]
    )

    if os.name == "posix":
        assert stat.S_IMODE(shared_directory.stat().st_mode) == 0o755


def test_cookie_file_round_trip_embeds_only_redactable_header_metadata(tmp_path):
    path = tmp_path / "cookies.txt"
    store = NetscapeCookieStore(path)
    original = _complete_session()

    store.save(original)
    loaded = store.load_session()

    assert loaded.uid == 123
    assert loaded.headers == original.headers
    assert {cookie.name for cookie in loaded.cookies} == {"csrftoken", "session"}
    assert loaded.redacted_metadata()["cookie_names"] == ["csrftoken", "session"]
    assert "session-value" not in str(loaded.redacted_metadata())
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_rejects_non_binance_cookie_domain(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_text(
        "# Netscape HTTP Cookie File\n.example.com\tTRUE\t/\tTRUE\t4102444800\tsession\tsecret\n",
        encoding="utf-8",
    )

    with pytest.raises(SessionSecurityError, match="non-Binance"):
        NetscapeCookieStore(path).load_cookies()


def test_rejects_duplicate_embedded_metadata(tmp_path):
    path = tmp_path / "cookies.txt"
    store = NetscapeCookieStore(path)
    store.save(_complete_session())
    text = path.read_text(encoding="utf-8")
    metadata_line = next(
        line for line in text.splitlines() if line.startswith("# binance-chat-api-session-v1 ")
    )
    path.write_text(text + metadata_line + "\n", encoding="utf-8")

    with pytest.raises(SessionSecurityError, match="duplicate"):
        store.load_cookies()


def test_playwright_cookie_conversion_preserves_security_attributes():
    original = [
        CookieEntry(
            name="session",
            value="secret",
            domain=".binance.com",
            secure=True,
            expires=4102444800,
            http_only=True,
            same_site="None",
            include_subdomains=True,
        )
    ]

    browser_form = to_playwright_cookies(original)
    restored = from_playwright_cookies(browser_form)

    assert restored[0].name == "session"
    assert restored[0].http_only is True
    assert restored[0].same_site == "None"
    assert restored[0].expires == 4102444800
