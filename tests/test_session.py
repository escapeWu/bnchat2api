from __future__ import annotations

import base64
import json
import os
import stat

import pytest

from binance_chat_api.exceptions import SessionError, SessionSecurityError
from binance_chat_api.session import CookieEntry, SessionStore, import_curl, import_fetch


def sample_curl(host: str = "www.binance.com") -> str:
    return f"""curl 'https://{host}/bapi/c2c/v1/friendly/binance-chat/common/token' \\
      -H 'bnc-uuid: uuid-value' \\
      -H 'clienttype: web' \\
      -H 'csrftoken: csrf-value' \\
      -H 'device-info: device-value' \\
      -H 'fvideo-id: {"f" * 40}' \\
      -H 'fvideo-token: fvideo-value' \\
      -H 'lang: zh-CN' \\
      -H 'x-passthrough-token: passthrough-value' \\
      -H 'Cookie: csrftoken=csrf-value; session=session-value' \\
      --data-raw '{{}}'"""


def test_import_and_store_round_trip(tmp_path):
    session = import_curl(sample_curl(), note="test")
    assert session.headers["clienttype"] == "web"
    assert sorted(cookie.name for cookie in session.cookies) == ["csrftoken", "session"]

    path = tmp_path / "binance.session"
    store = SessionStore(path)
    store.save(session)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    loaded = store.load()
    assert loaded.note == "test"
    assert loaded.headers == session.headers
    assert loaded.redacted_metadata()["cookie_names"] == ["csrftoken", "session"]
    assert "session-value" not in str(loaded.redacted_metadata())


def test_session_store_does_not_change_existing_parent_permissions(tmp_path):
    shared_directory = tmp_path / "shared"
    shared_directory.mkdir(mode=0o755)
    if os.name == "posix":
        os.chmod(shared_directory, 0o755)

    SessionStore(shared_directory / "binance.session").save(import_curl(sample_curl()))

    if os.name == "posix":
        assert stat.S_IMODE(shared_directory.stat().st_mode) == 0o755


def test_rejects_non_binance_host():
    with pytest.raises(SessionSecurityError):
        import_curl(sample_curl("example.com"))


def test_rejects_csrf_mismatch():
    with pytest.raises(SessionSecurityError):
        import_curl(sample_curl().replace("csrftoken=csrf-value", "csrftoken=wrong"))


def test_rejects_invalid_cookie_names_from_curl():
    with pytest.raises(SessionSecurityError, match="cookie name"):
        import_curl(sample_curl().replace("session=session-value", "bad name=value"))


def test_import_supports_long_url_option():
    original = sample_curl()
    url, remainder = original.split(" \\\n", 1)
    request_url = url.removeprefix("curl ").strip("'")
    session = import_curl(f"curl --url={request_url!r} \\\n{remainder}")
    assert session.imported_from_host == "www.binance.com"


def test_import_fetch_combines_allowlisted_headers_with_cookies():
    browser_user_agent = "Mozilla/5.0 Test Chrome/150.0.0.0"
    device_info = base64.b64encode(json.dumps({"user_agent": browser_user_agent}).encode()).decode()
    options = {
        "headers": {
            "accept": "*/*",
            "bnc-uuid": "uuid-value",
            "clienttype": "web",
            "csrftoken": "csrf-value",
            "device-info": device_info,
            "fvideo-id": "f" * 40,
            "fvideo-token": "fvideo-value",
            "lang": "zh-CN",
            "x-passthrough-token": "",
            "x-trace-id": "must-not-be-persisted",
        },
        "body": json.dumps({"groupId": "example"}),
        "method": "POST",
        "credentials": "include",
    }
    statement = (
        "fetch("
        + json.dumps("https://www.binance.com/bapi/c2c/v2/private/c2c/chat/mark-message-read")
        + ", "
        + json.dumps(options)
        + ");"
    )
    session = import_fetch(
        statement,
        [
            CookieEntry(name="csrftoken", value="csrf-value"),
            CookieEntry(name="session", value="session-value"),
        ],
    )

    assert session.headers["fvideo-id"] == "f" * 40
    assert session.headers["x-passthrough-token"] == ""
    assert session.headers["user-agent"] == browser_user_agent
    assert "x-trace-id" not in session.headers
    assert session.redacted_metadata()["cookie_names"] == ["csrftoken", "session"]


def test_import_fetch_never_accepts_trailing_javascript():
    statement = (
        'fetch("https://www.binance.com/example", '
        '{"headers": {"clienttype": "web"}}); globalThis.compromised = true'
    )
    with pytest.raises(SessionError, match="trailing content"):
        import_fetch(statement, [CookieEntry(name="session", value="secret")])


def test_session_rejects_cookie_domain_with_control_prefix():
    with pytest.raises(SessionSecurityError, match="non-Binance"):
        import_fetch(
            'fetch("https://www.binance.com/example", {"headers": {"clienttype": "web"}})',
            [CookieEntry(name="session", value="secret", domain="evil\n.binance.com")],
        )
