from __future__ import annotations

import pytest
from conftest import make_session
from fastapi.testclient import TestClient
from pydantic import SecretStr

from binance_chat_api.app import create_app
from binance_chat_api.config import Settings
from binance_chat_api.cookie_file import NetscapeCookieStore
from binance_chat_api.models import MessageListResponse, UnreadChat, UnreadListResponse
from binance_chat_api.protocol import SessionType

VALID_COOKIE_TEXT = (
    "# Netscape HTTP Cookie File\n"
    "#HttpOnly_.binance.com\tTRUE\t/\tTRUE\t4102444800\tcsrftoken\tdummy-csrf\n"
    ".binance.com\tTRUE\t/\tTRUE\t4102444800\tsession\tdummy-session\n"
)


def test_history_http_default_rows_is_100(tmp_path):
    observed: dict[str, object] = {}
    settings = Settings(
        session_path=tmp_path / "missing.session", auto_connect=False, _env_file=None
    )

    class FakeClient:
        async def stop(self) -> None:
            return None

        async def list_messages(self, session_id: str, **kwargs: object) -> MessageListResponse:
            observed["session_id"] = session_id
            observed.update(kwargs)
            return MessageListResponse(messages=[], has_more=False)

    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.client = FakeClient()
        response = client.get("/v1/chats/session-id/messages")

    assert response.status_code == 200
    assert observed == {
        "session_id": "session-id",
        "rows": 100,
        "direction": "down",
        "min_msg_id": None,
        "session_type": "PRIVATE",
    }


def test_history_openapi_default_rows_is_100(tmp_path):
    settings = Settings(
        session_path=tmp_path / "missing.session", auto_connect=False, _env_file=None
    )
    schema = create_app(settings).openapi()
    parameters = schema["paths"]["/v1/chats/{session_id}/messages"]["get"]["parameters"]
    rows = next(parameter for parameter in parameters if parameter["name"] == "rows")
    assert rows["schema"]["default"] == 100


def test_unread_and_mark_read_http_routes(tmp_path):
    observed: dict[str, object] = {}
    settings = Settings(
        session_path=tmp_path / "missing.session", auto_connect=False, _env_file=None
    )

    class FakeClient:
        async def stop(self) -> None:
            return None

        async def list_unread(self, **kwargs: object) -> UnreadListResponse:
            observed["unread"] = kwargs
            return UnreadListResponse(
                chats=[
                    UnreadChat(
                        session_id="session-1",
                        session_name="Alice",
                        session_type=SessionType.PRIVATE,
                        unread_count=2,
                        last_message_id="message-2",
                    )
                ],
                total=1,
                unread_total=2,
            )

        async def mark_message_read(self, session_id: str) -> int:
            observed["read"] = session_id
            return 1

    with TestClient(create_app(settings)) as client:
        client.app.state.runtime.client = FakeClient()
        unread = client.get("/v1/unread?rows=50&session_type=PRIVATE")
        marked = client.post("/v1/chats/session-1/read")

    assert unread.status_code == 200
    assert unread.json() == {
        "chats": [
            {
                "session_id": "session-1",
                "session_name": "Alice",
                "session_type": "PRIVATE",
                "unread_count": 2,
                "last_message_id": "message-2",
                "last_message_time": None,
                "last_message": None,
            }
        ],
        "total": 1,
        "unread_total": 2,
    }
    assert marked.status_code == 200
    assert marked.json() == {"session_id": "session-1", "marked": True, "result": 1}
    assert observed == {
        "unread": {
            "rows": 50,
            "include_archived": False,
            "session_type": SessionType.PRIVATE,
        },
        "read": "session-1",
    }


def test_health_without_session(tmp_path):
    settings = Settings(
        session_path=tmp_path / "missing.session", auto_connect=False, _env_file=None
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        payload = response.json()
        assert payload == {"ok": True, "state": "NO_SESSION", "connected": False}


def test_webui_is_available_without_session(tmp_path):
    settings = Settings(
        session_path=tmp_path / "missing.session", auto_connect=False, _env_file=None
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert "BN Chat Dev Console" in response.text
        assert response.headers["cache-control"] == "no-store"


def test_remote_bind_requires_api_key(tmp_path):
    settings = Settings(
        session_path=tmp_path / "missing.session",
        host="0.0.0.0",
        api_key=None,
        _env_file=None,
    )
    with pytest.raises(ValueError, match="API_KEY"):
        create_app(settings)


def test_api_key_protects_v1_but_not_health(tmp_path):
    settings = Settings(
        session_path=tmp_path / "missing.session",
        auto_connect=False,
        api_key=SecretStr("secret"),
        _env_file=None,
    )
    with TestClient(create_app(settings)) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/v1/status").status_code == 401
        authorized = client.get("/v1/status", headers={"X-API-Key": "secret"})
        assert authorized.status_code == 200
        assert authorized.json()["state"] == "NO_SESSION"


def test_missing_cookie_file_reports_no_session_and_restart_is_recoverable(tmp_path):
    cookie_file = tmp_path / "missing-cookies.txt"
    settings = Settings(cookie_file=cookie_file, auto_connect=False, _env_file=None)
    with TestClient(create_app(settings)) as client:
        status = client.get("/v1/status")
        assert status.status_code == 200
        assert status.json()["state"] == "NO_SESSION"
        assert str(cookie_file) in status.json()["last_error"]

        restarted = client.post("/v1/client/restart")
        assert restarted.status_code == 200
        assert restarted.json()["state"] == "NO_SESSION"


def test_cookie_runtime_reloads_file_on_restart(tmp_path, monkeypatch):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("placeholder", encoding="utf-8")
    calls: list[tuple[str, dict[str, object]]] = []

    async def fake_prepare(store, **options):
        calls.append((str(store.path), options))
        return make_session()

    monkeypatch.setattr("binance_chat_api.app.prepare_cookie_session", fake_prepare)
    settings = Settings(cookie_file=cookie_file, auto_connect=False, _env_file=None)
    with TestClient(create_app(settings)) as client:
        initial = client.get("/v1/status").json()
        assert initial["state"] == "DISCONNECTED"

        restarted = client.post("/v1/client/restart")
        assert restarted.status_code == 200
        assert restarted.json()["state"] == "DISCONNECTED"

    assert [path for path, _ in calls] == [
        str(cookie_file.resolve()),
        str(cookie_file.resolve()),
    ]
    assert all(options["attempts"] == 2 for _, options in calls)


def test_cookie_upload_is_authenticated_and_recovers_missing_session(tmp_path, monkeypatch):
    cookie_file = tmp_path / "cookies.txt"

    async def fake_prepare(store, **_):
        assert {cookie.name for cookie in store.load_cookies()} == {"csrftoken", "session"}
        return make_session()

    monkeypatch.setattr("binance_chat_api.app.prepare_cookie_session", fake_prepare)
    settings = Settings(
        cookie_file=cookie_file,
        auto_connect=False,
        api_key=SecretStr("secret"),
        _env_file=None,
    )
    with TestClient(create_app(settings)) as client:
        unauthorized = client.put(
            "/v1/session/cookies",
            content=VALID_COOKIE_TEXT,
            headers={"Content-Type": "text/plain"},
        )
        assert unauthorized.status_code == 401
        assert not cookie_file.exists()

        imported = client.put(
            "/v1/session/cookies",
            content=VALID_COOKIE_TEXT,
            headers={"Content-Type": "text/plain", "X-API-Key": "secret"},
        )
        assert imported.status_code == 200
        assert imported.json()["saved"] is True
        assert imported.json()["cookie_count"] == 2
        assert imported.json()["status"]["state"] == "DISCONNECTED"

    assert {cookie.name for cookie in NetscapeCookieStore(cookie_file).load_cookies()} == {
        "csrftoken",
        "session",
    }


def test_cookie_upload_returns_safe_client_error_when_persistence_fails(tmp_path, monkeypatch):
    cookie_file = tmp_path / "cookies.txt"

    def fail_save(*_):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(NetscapeCookieStore, "save_cookies", fail_save)
    settings = Settings(cookie_file=cookie_file, auto_connect=False, _env_file=None)
    with TestClient(create_app(settings)) as client:
        response = client.put(
            "/v1/session/cookies",
            content=VALID_COOKIE_TEXT,
            headers={"Content-Type": "text/plain"},
        )

    assert response.status_code == 400
    assert response.json()["detail"] == "cannot persist Cookie file: Operation not permitted"


@pytest.mark.parametrize(
    "cookie_text, expected",
    [
        ("", "contains no cookies"),
        (
            "# Netscape HTTP Cookie File\n"
            ".example.com\tTRUE\t/\tTRUE\t4102444800\tsession\tsecret\n",
            "non-Binance",
        ),
        (
            "# Netscape HTTP Cookie File\n.binance.com\tTRUE\t/\tTRUE\t1\tsession\texpired\n",
            "no unexpired",
        ),
    ],
)
def test_cookie_upload_rejects_empty_unsafe_or_expired_jar(tmp_path, cookie_text, expected):
    cookie_file = tmp_path / "cookies.txt"
    settings = Settings(cookie_file=cookie_file, auto_connect=False, _env_file=None)
    with TestClient(create_app(settings)) as client:
        response = client.put(
            "/v1/session/cookies",
            content=cookie_text,
            headers={"Content-Type": "text/plain"},
        )
        assert response.status_code == 400
        assert expected in response.json()["detail"]
        assert not cookie_file.exists()


def test_empty_or_expired_cookie_file_does_not_block_http_startup(tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n.binance.com\tTRUE\t/\tTRUE\t1\tsession\texpired\n",
        encoding="utf-8",
    )
    settings = Settings(cookie_file=cookie_file, auto_connect=False, _env_file=None)
    with TestClient(create_app(settings)) as client:
        assert client.get("/healthz").status_code == 200
        status_response = client.get("/v1/status")
        assert status_response.status_code == 200
        assert status_response.json()["state"] == "NO_SESSION"
