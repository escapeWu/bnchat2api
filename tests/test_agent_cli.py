from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from pydantic import SecretStr

from binance_chat_api import agent_cli
from binance_chat_api.config import Settings


def _args(*arguments: str):
    return agent_cli._parser().parse_args(list(arguments))


def _settings(*, api_key: str | None = "test-key", host_port: int = 8123) -> Settings:
    return Settings(
        api_key=SecretStr(api_key) if api_key is not None else None,
        host_port=host_port,
        _env_file=None,
    )


def test_agent_settings_uses_user_config_outside_project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    config = home / ".config" / "bnchat2api" / "agent.env"
    config.parent.mkdir(parents=True)
    config.write_text(
        "BINANCE_CHAT_API_URL=http://127.0.0.1:8111\n"
        "BINANCE_CHAT_API_KEY=local-agent-key\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(agent_cli.AGENT_ENV_FILE_VARIABLE, raising=False)
    monkeypatch.chdir(tmp_path)

    settings = agent_cli._agent_settings()

    assert settings.api_url == "http://127.0.0.1:8111"
    assert settings.api_key_value() == "local-agent-key"


@pytest.mark.asyncio
async def test_status_uses_settings_url_and_api_key_header(capsys):
    observed: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        observed["url"] = str(request.url)
        observed["api_key"] = request.headers.get("x-api-key")
        return httpx.Response(200, json={"state": "CONNECTED", "connected": True})

    result = await agent_cli._run(
        _args("status"),
        settings=_settings(),
        transport=httpx.MockTransport(handler),
    )

    assert result == 0
    assert observed == {
        "url": "http://127.0.0.1:8123/v1/status",
        "api_key": "test-key",  # pragma: allowlist secret
    }
    assert json.loads(capsys.readouterr().out) == {"state": "CONNECTED", "connected": True}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested_type", "expected_type"),
    [("private", "PRIVATE"), ("group", "GROUP")],
)
async def test_chats_filters_session_type(requested_type, expected_type, capsys):
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chats"
        assert request.url.params["rows"] == "100"
        return httpx.Response(
            200,
            json={
                "chats": [
                    {"sessionId": "private-1", "sessionType": "private"},
                    {"sessionId": "group-1", "sessionType": "GROUP"},
                ],
                "total": 2,
            },
        )

    await agent_cli._run(
        _args("chats", "--type", requested_type),
        settings=_settings(api_key=None),
        transport=httpx.MockTransport(handler),
    )
    output = json.loads(capsys.readouterr().out)
    assert [chat["sessionId"] for chat in output["chats"]] == [
        "private-1" if expected_type == "PRIVATE" else "group-1"
    ]
    assert output["total"] == 2
    assert output["total_available"] == 2
    assert output["returned"] == 1


@pytest.mark.asyncio
async def test_unread_uses_normalized_endpoint_and_type(capsys):
    observed: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        observed["path"] = request.url.path
        observed["params"] = dict(request.url.params)
        return httpx.Response(
            200,
            json={
                "chats": [{"session_id": "session-1", "unread_count": 2}],
                "total": 1,
                "unread_total": 2,
            },
        )

    await agent_cli._run(
        _args("unread", "--type", "private", "--limit", "50"),
        settings=_settings(api_key=None),
        transport=httpx.MockTransport(handler),
    )

    assert observed == {
        "path": "/v1/unread",
        "params": {"rows": "50", "archived": "false", "session_type": "PRIVATE"},
    }
    output = json.loads(capsys.readouterr().out)
    assert output["returned"] == 1
    assert output["unread_total"] == 2
    assert output["type"] == "private"


@pytest.mark.asyncio
async def test_read_posts_encoded_session_id(capsys):
    observed: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        observed["method"] = request.method
        observed["path"] = request.url.raw_path.decode()
        return httpx.Response(
            200,
            json={"session_id": "session/with space", "marked": True, "result": 1},
        )

    await agent_cli._run(
        _args("read", "session/with space"),
        settings=_settings(api_key=None),
        transport=httpx.MockTransport(handler),
    )

    assert observed == {"method": "POST", "path": "/v1/chats/session%2Fwith%20space/read"}
    assert json.loads(capsys.readouterr().out)["marked"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("session_type", ["private", "group"])
async def test_send_session_id_payload_uses_explicit_type(session_type, capsys):
    observed: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        observed.update(json.loads(request.content))
        return httpx.Response(200, json={"accepted": True, "session_type": session_type.upper()})

    await agent_cli._run(
        _args(
            "send",
            "--session-id",
            "session-1",
            "--type",
            session_type,
            "--text",
            "hello",
            "--no-wait",
            "--idempotency-key",
            "550e8400-e29b-41d4-a716-446655440000",
        ),
        settings=_settings(api_key=None),
        transport=httpx.MockTransport(handler),
    )

    assert observed == {
        "text": "hello",
        "wait_ack": False,
        "session_id": "session-1",
        "session_type": session_type.upper(),
        "idempotency_key": "550e8400-e29b-41d4-a716-446655440000",
    }
    assert json.loads(capsys.readouterr().out)["accepted"] is True


@pytest.mark.asyncio
async def test_send_target_leaves_type_resolution_to_server(capsys):
    observed: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        observed.update(json.loads(request.content))
        return httpx.Response(200, json={"accepted": True, "session_type": "GROUP"})

    await agent_cli._run(
        _args("send", "--target", "Exact Group", "--type", "private", "--text", "hello"),
        settings=_settings(api_key=None),
        transport=httpx.MockTransport(handler),
    )

    assert observed == {"text": "hello", "wait_ack": True, "target": "Exact Group"}
    assert json.loads(capsys.readouterr().out)["session_type"] == "GROUP"


@pytest.mark.asyncio
async def test_history_defaults_to_100_and_encodes_session_id(capsys):
    observed: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        observed["path"] = request.url.raw_path.decode()
        observed["params"] = dict(request.url.params)
        return httpx.Response(200, json={"messages": [], "has_more": False})

    await agent_cli._run(
        _args(
            "history",
            "session/with space",
            "--type",
            "group",
            "--direction",
            "up",
            "--before",
            "42",
        ),
        settings=_settings(api_key=None),
        transport=httpx.MockTransport(handler),
    )

    assert observed["path"].startswith("/v1/chats/session%2Fwith%20space/messages?")
    assert observed["params"] == {
        "rows": "100",
        "direction": "up",
        "session_type": "GROUP",
        "min_msg_id": "42",
    }
    assert json.loads(capsys.readouterr().out)["messages"] == []


def test_http_error_is_json_stderr_and_nonzero(monkeypatch, capsys):
    async def fail(_args, **_kwargs):
        raise agent_cli.AgentCliError("http_error", "invalid API key", status_code=401)

    monkeypatch.setattr(agent_cli, "_run", fail)
    exit_code = agent_cli.main(["status"])

    captured = capsys.readouterr()
    assert exit_code != 0
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "error": {"type": "http_error", "message": "invalid API key"},
        "status_code": 401,
    }


@pytest.mark.asyncio
async def test_events_outputs_ndjson_and_summary(capsys):
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=': heartbeat\n\nevent: message\ndata: {"id": 1}\n\ndata: {"id": 2}\n\n',
            headers={"content-type": "text/event-stream"},
        )

    await agent_cli._run(
        _args("events", "--limit", "1"),
        settings=_settings(api_key=None),
        transport=httpx.MockTransport(handler),
    )

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines == [
        {"id": 1},
        {"summary": True, "received": 1, "limit": 1, "timed_out": False, "reason": "limit"},
    ]


class _SlowEventStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        await asyncio.sleep(0.05)
        yield b'data: {"id": 1}\n\n'


@pytest.mark.asyncio
async def test_events_timeout_without_messages_outputs_summary(capsys):
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=_SlowEventStream(),
            headers={"content-type": "text/event-stream"},
        )

    await agent_cli._run(
        _args("--timeout", "0.01", "events", "--limit", "0"),
        settings=_settings(api_key=None),
        transport=httpx.MockTransport(handler),
    )

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines == [
        {"summary": True, "received": 0, "limit": 0, "timed_out": True, "reason": "timeout"}
    ]


@pytest.mark.asyncio
async def test_invalid_sse_json_is_structured_error():
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="data: not-json\n\n")

    with pytest.raises(agent_cli.AgentCliError, match="invalid JSON"):
        await agent_cli._run(
            _args("events"),
            settings=_settings(api_key=None),
            transport=httpx.MockTransport(handler),
        )
