# Local Agent API

Use the `bnchat` CLI unless direct HTTP access is necessary. The default base URL is
`BINANCE_CHAT_API_URL`, otherwise `http://127.0.0.1:${BINANCE_CHAT_HOST_PORT:-8102}`.
All `/v1/*` routes require `X-API-Key` when configured. Never print or request that key.
The CLI loads an explicitly selected `BINANCE_CHAT_AGENT_ENV_FILE`, otherwise the current
`.env`, then `~/.config/bnchat2api/agent.env`.

## Reliable unread workflow

1. `GET /v1/unread?rows=100&session_type=PRIVATE|GROUP`
2. `GET /v1/chats/{session_id}/messages?rows=100&session_type=PRIVATE|GROUP`
3. Process the returned messages.
4. `POST /v1/chats/{session_id}/read`

`/v1/unread` returns:

```json
{
  "chats": [
    {
      "session_id": "...",
      "session_name": "...",
      "session_type": "PRIVATE",
      "unread_count": 2,
      "last_message_id": "...",
      "last_message_time": 1700000000000,
      "last_message": {}
    }
  ],
  "total": 1,
  "unread_total": 2
}
```

`POST /v1/chats/{session_id}/read` returns `session_id`, `marked`, and the upstream
integer `result`. A successful HTTP response means Binance accepted the operation.

## Other routes

- `GET /v1/status`: connection state.
- `GET /v1/chats`: raw upstream session list, including `unreadMessageCount`.
- `POST /v1/messages`: send text by exact `session_id` or exact target name.
- `GET /v1/events`: live SSE frames. It has no durable replay; reconnect by querying unread.
- `PUT /v1/session/cookies`: operator-only credential recovery, not an Agent workflow.

For incoming events, require `msgType == "U_TEXT"` and `self == false`. Do not mark read
until downstream processing has completed. Reuse the same UUID v4 idempotency key only when
retrying the same logical outbound message after an uncertain acknowledgement.
