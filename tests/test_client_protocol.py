from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from conftest import make_session

from binance_chat_api.client import BinanceChatClient
from binance_chat_api.protocol import ClientState, MessageType, SessionType


class DummyWebSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, payload: str) -> None:
        self.sent.append(payload)

    async def close(self, **_: object) -> None:
        return None


@pytest.mark.asyncio
async def test_send_text_frame_and_confirmation():
    client = BinanceChatClient(make_session(), ack_timeout_seconds=1)
    socket = DummyWebSocket()
    client._ws = socket
    client.state = ClientState.CONNECTED

    task = asyncio.create_task(client.send_text("123456", "hello"))
    await asyncio.sleep(0)
    sent = json.loads(socket.sent[0])

    assert sent == {
        "msgType": "U_TEXT",
        "content": "hello",
        "localId": sent["localId"],
        "self": True,
        "sessionId": "123456",
        "sessionType": "PRIVATE",
        "timestamp": sent["timestamp"],
        "sendStatus": 0,
        "mentionUsers": None,
        "refMsgIds": None,
    }
    assert len(sent["localId"]) == 36
    assert len(str(sent["timestamp"])) == 13

    await client._handle_frame(
        json.dumps(
            {
                "msgType": MessageType.TEXT,
                "localId": sent["localId"],
                "self": True,
                "sessionId": "123456",
                "sessionType": "PRIVATE",
                "msgId": "server-message-id",
                "status": 1,
                "seqNo": 42,
                "timestamp": sent["timestamp"],
            }
        )
    )
    result = await task
    assert result.message_id == "server-message-id"
    assert result.sequence == 42
    assert result.session_type == SessionType.PRIVATE


@pytest.mark.asyncio
async def test_confirmation_must_match_pending_session():
    client = BinanceChatClient(make_session(), ack_timeout_seconds=1)
    socket = DummyWebSocket()
    client._ws = socket
    client.state = ClientState.CONNECTED

    task = asyncio.create_task(client.send_text("123456", "hello"))
    await asyncio.sleep(0)
    sent = json.loads(socket.sent[0])
    await client._handle_frame(
        json.dumps(
            {
                "msgType": "U_TEXT",
                "localId": sent["localId"],
                "self": True,
                "sessionId": "wrong-session",
                "sessionType": "PRIVATE",
            }
        )
    )
    assert not task.done()

    await client._handle_frame(
        json.dumps(
            {
                "msgType": "U_ACK",
                "localId": sent["localId"],
                "sessionId": "123456",
                "sessionType": "PRIVATE",
            }
        )
    )
    assert (await task).accepted is True


@pytest.mark.asyncio
async def test_heartbeat_is_not_published():
    client = BinanceChatClient(make_session())
    client._awaiting_pong = True
    await client._handle_frame('{"msgType":"HEART_BEAT"}')
    assert client._awaiting_pong is False


@pytest.mark.asyncio
async def test_chat_list_request_shape():
    observed: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        observed["path"] = request.url.path
        observed["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"code": "000000", "message": None, "data": [], "total": 0, "success": True},
        )

    client = BinanceChatClient(make_session(), http_transport=httpx.MockTransport(handler))
    result = await client.list_chats()
    assert result.total == 0
    assert observed == {
        "path": "/bapi/c2c/v3/private/binance-chat/chat-list",
        "body": {
            "rows": 20,
            "direction": "DOWN",
            "isArchived": False,
            "sessionListType": 0,
            "scenario": 1,
            "entry": "Homepage",
        },
    }
    assert client._http is not None
    await client._http.aclose()


@pytest.mark.asyncio
async def test_message_list_default_rows_is_100():
    observed: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        observed["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"code": "000000", "success": True, "data": {"messages": []}},
        )

    client = BinanceChatClient(make_session(), http_transport=httpx.MockTransport(handler))
    result = await client.list_messages("session-id")
    assert result.messages == []
    assert observed["body"]["rows"] == 100
    assert client._http is not None
    await client._http.aclose()


@pytest.mark.asyncio
async def test_unread_normalization_and_mark_read_request_shape():
    observed: list[tuple[str, dict[str, object]]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        observed.append((request.url.path, body))
        if request.url.path.endswith("chat-list"):
            return httpx.Response(
                200,
                json={
                    "code": "000000",
                    "success": True,
                    "data": [
                        {
                            "sessionId": "private-1",
                            "sessionName": "Alice",
                            "sessionType": "PRIVATE",
                            "unreadMessageCount": 3,
                            "lastMessageTime": 1234,
                            "lastUnifiedMessage": {
                                "msgId": "message-3",
                                "content": "hello",
                            },
                        },
                        {
                            "sessionId": "group-1",
                            "sessionType": "GROUP",
                            "unreadMessageCount": 2,
                        },
                        {
                            "sessionId": "read-1",
                            "sessionType": "PRIVATE",
                            "unreadMessageCount": 0,
                        },
                    ],
                    "total": 3,
                },
            )
        return httpx.Response(
            200,
            json={"code": "000000", "success": True, "data": 1},
        )

    client = BinanceChatClient(make_session(), http_transport=httpx.MockTransport(handler))
    unread = await client.list_unread(session_type=SessionType.PRIVATE)
    result = await client.mark_message_read("private-1")

    assert unread.model_dump(mode="json") == {
        "chats": [
            {
                "session_id": "private-1",
                "session_name": "Alice",
                "session_type": "PRIVATE",
                "unread_count": 3,
                "last_message_id": "message-3",
                "last_message_time": 1234,
                "last_message": {"msgId": "message-3", "content": "hello"},
            }
        ],
        "total": 1,
        "unread_total": 3,
    }
    assert result == 1
    assert observed[0][0].endswith("/chat-list")
    assert observed[1] == (
        "/bapi/c2c/v2/private/c2c/chat/mark-message-read",
        {"groupId": "private-1"},
    )
    assert client._http is not None
    await client._http.aclose()
