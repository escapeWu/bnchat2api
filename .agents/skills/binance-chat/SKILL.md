---
name: binance-chat
description: Operate the local bnchat2api service for Binance Square Chat. Use when an Agent needs to inspect private or group sessions, list unread conversations, read history, mark processed conversations read, wait for new messages, or send a requested text message.
---

# Binance Chat Agent

Use the `bnchat` CLI for all operations. Read [references/api.md](references/api.md) only when direct REST integration or response fields are required.

## Preconditions

1. Run `bnchat status` and continue only when the returned `state` is `CONNECTED` and `connected` is true.
2. Treat a non-zero exit or a JSON error on stderr as a failed operation. Do not retry blindly.
3. The CLI talks only to the local Docker FastAPI service. The service is the only component that connects to Binance.
4. The CLI reads the current `.env`, then `~/.config/bnchat2api/agent.env`; never read either file yourself.

## Find A Session

1. Use `bnchat chats --type private --limit 100` for private chats.
2. Use `bnchat chats --type group --limit 100` for group chats.
3. Use `bnchat chats --type all --limit 100` when the chat type is unknown. Add `--archived` only when archived chats are required.
4. Read the exact `sessionId` from the returned `chats` array. Use `returned` to distinguish the filtered result count from `total` or `total_available`.
5. Session type matching is case-insensitive in the CLI, but send and history options use the lowercase values `private` and `group`.

## Send A Message

1. Prefer an exact session ID and explicitly select its type:
   `bnchat send --session-id SESSION_ID --type private --text 'message'`
2. Use `--type group` for a group session ID.
3. Use `--target 'Exact Name'` only as a precise-name fallback. In target mode the server resolves the actual session type; do not rely on a local guessed type.
4. Select exactly one of `--text TEXT` and `--text-file FILE`. Use `--text-file -` to read the message from standard input.
5. Use `--no-wait` only when acknowledgement waiting is not needed.
6. For a delivery timeout, retry the same logical message only by reusing the same UUID v4 with `--idempotency-key`. Never create a new UUID for that retry.
7. Never send an empty message. The service limit is 10,000 characters.

## Read History

1. Run `bnchat history SESSION_ID --type private` or use `--type group` for a group session.
2. History defaults to 100 messages and the maximum is 100. Use `--limit N` for a smaller page.
3. Use `--direction up` or `--direction down` as needed.
4. Use `--before MESSAGE_ID` to page with `min_msg_id`.
5. Quote or otherwise protect session IDs containing shell-special characters.

## Process Unread Messages

1. Run `bnchat unread --type all --limit 100` to get server-authoritative unread sessions.
2. For each returned session, read its history with the exact `session_id` and `session_type`.
3. Process the messages before changing their read state.
4. Only after processing succeeds, run `bnchat read SESSION_ID`.
5. Never mark a session read merely because it appeared in `unread` or an event arrived.
6. After an event-stream timeout or reconnect, run `bnchat unread` again. SSE is live delivery, not durable replay.

## Wait For Events

1. Use `bnchat events` to wait for one event. It emits each valid SSE `data:` object as one NDJSON line and then a JSON summary.
2. Use `bnchat events --limit N` for a finite number of events.
3. Use `bnchat events --limit 0 --timeout SECONDS` for continuous waiting with a bounded total wait. The timeout defaults to the global timeout; the global form is `bnchat --timeout SECONDS events --limit 0`.
4. A timeout with no event is a normal result with `timed_out: true` in the summary. Do not leave an Agent waiting without a finite timeout.
5. Heartbeats and SSE comments are ignored. Treat an invalid event JSON error as a failed operation.
6. Treat only `msgType=U_TEXT` with `self=false` as a new incoming text message. Reconcile with `bnchat unread` before taking action.

## Credential And Transport Rules

- Never inspect, read, print, transmit, or request a Cookie, cookies.txt, browser header, or API key.
- Do not add an `--api-key` option. The CLI obtains the API key only from Settings/environment and sends it as `X-API-Key` when configured.
- The transport is always `Agent -> local Docker FastAPI HTTP API -> Binance`; incoming events return through `Binance -> Docker service -> local SSE -> Agent`.
- Use `--url URL` only to select the local FastAPI endpoint explicitly. The default is `BINANCE_CHAT_API_URL`, then `http://127.0.0.1:${BINANCE_CHAT_HOST_PORT:-8102}`.
