from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from .config import Settings

DEFAULT_TIMEOUT = 30.0
MAX_MESSAGE_LENGTH = 10_000
AGENT_ENV_FILE_VARIABLE = "BINANCE_CHAT_AGENT_ENV_FILE"
DEFAULT_AGENT_ENV_FILE = Path("~/.config/bnchat2api/agent.env")


class AgentCliError(Exception):
    def __init__(self, kind: str, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.status_code = status_code


def _positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive number") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return parsed


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a non-negative integer") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return parsed


def _bounded_limit(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer between 1 and 100") from exc
    if not 1 <= parsed <= 100:
        raise argparse.ArgumentTypeError("must be an integer between 1 and 100")
    return parsed


def _error_json(kind: str, message: str, *, status_code: int | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"error": {"type": kind, "message": message}}
    if status_code is not None:
        payload["status_code"] = status_code
    return payload


def _write_error(error: AgentCliError) -> None:
    print(
        json.dumps(
            _error_json(error.kind, error.message, status_code=error.status_code),
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        file=sys.stderr,
    )


def _redact(value: Any, secret: str | None) -> Any:
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, "[redacted]")
    if isinstance(value, list):
        return [_redact(item, secret) for item in value]
    if isinstance(value, dict):
        return {key: _redact(item, secret) for key, item in value.items()}
    return value


def _write_json(value: Any, *, pretty: bool = False, secret: str | None = None) -> None:
    print(
        json.dumps(
            _redact(value, secret),
            ensure_ascii=False,
            indent=2 if pretty else None,
            separators=None if pretty else (",", ":"),
        )
    )


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        _write_error(AgentCliError("argument_error", message))
        raise SystemExit(2)


def _parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(
        prog="bnchat",
        description="Agent CLI for the local Binance Square Chat FastAPI service",
    )
    parser.add_argument("--url", help="local FastAPI service URL")
    parser.add_argument(
        "--timeout",
        type=_positive_float,
        default=DEFAULT_TIMEOUT,
        help="HTTP timeout and total event wait timeout in seconds",
    )
    parser.add_argument("--pretty", action="store_true", help="pretty-print non-streaming JSON")

    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("status", help="get service and connection status")

    chats = commands.add_parser("chats", help="list chat sessions")
    chats.add_argument("--limit", type=_bounded_limit, default=100)
    chats.add_argument("--type", choices=("all", "private", "group"), default="all")
    chats.add_argument("--archived", action="store_true")

    unread = commands.add_parser("unread", help="list server-authoritative unread sessions")
    unread.add_argument("--limit", type=_bounded_limit, default=100)
    unread.add_argument("--type", choices=("all", "private", "group"), default="all")
    unread.add_argument("--archived", action="store_true")

    read = commands.add_parser("read", help="mark one session read after processing it")
    read.add_argument("session_id")

    send = commands.add_parser("send", help="send one text message")
    destination = send.add_mutually_exclusive_group(required=True)
    destination.add_argument("--session-id")
    destination.add_argument("--target")
    send.add_argument("--type", choices=("private", "group"), default="private")
    message = send.add_mutually_exclusive_group(required=True)
    message.add_argument("--text")
    message.add_argument("--text-file", type=Path)
    send.add_argument("--no-wait", action="store_true")
    send.add_argument("--idempotency-key")

    history = commands.add_parser("history", help="read messages from one session")
    history.add_argument("session_id")
    history.add_argument("--type", choices=("private", "group"), default="private")
    history.add_argument("--limit", type=_bounded_limit, default=100)
    history.add_argument("--direction", choices=("up", "down"), default="down")
    history.add_argument("--before", dest="min_msg_id")

    events = commands.add_parser("events", help="stream new events as NDJSON")
    events.add_argument("--limit", type=_non_negative_int, default=1)
    events.add_argument(
        "--timeout",
        dest="event_timeout",
        type=_positive_float,
        default=None,
        help="total event wait timeout; defaults to global --timeout",
    )
    return parser


def _service_url(settings: Settings, override: str | None) -> str:
    url = override or settings.api_url or f"http://127.0.0.1:{settings.host_port}"
    return url.rstrip("/")


def _agent_settings() -> Settings:
    explicit = os.environ.get(AGENT_ENV_FILE_VARIABLE)
    if explicit:
        return Settings(_env_file=Path(explicit).expanduser())
    if Path(".env").is_file():
        return Settings()
    user_config = DEFAULT_AGENT_ENV_FILE.expanduser()
    if user_config.is_file():
        return Settings(_env_file=user_config)
    return Settings(_env_file=None)


def _detail_from_response(response: httpx.Response, secret: str | None = None) -> str:
    try:
        payload = response.json()
    except ValueError:
        return f"HTTP {response.status_code} from local API"
    if isinstance(payload, dict) and payload.get("detail") is not None:
        detail = payload["detail"]
        if isinstance(detail, str):
            return _redact(detail, secret)
        return json.dumps(_redact(detail, secret), ensure_ascii=False, separators=(",", ":"))
    return f"HTTP {response.status_code} from local API"


class _Api:
    def __init__(
        self,
        base_url: str,
        timeout: float,
        api_key: str | None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url
        self.timeout = timeout
        self.api_key = api_key
        options: dict[str, Any] = {
            "headers": {"X-API-Key": api_key} if api_key else {},
            "timeout": timeout,
        }
        if transport is not None:
            options["transport"] = transport
        self.client = httpx.AsyncClient(**options)

    async def __aenter__(self) -> _Api:
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.client.__aexit__(None, None, None)

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        try:
            response = await self.client.request(
                method,
                self._url(path),
                params=params,
                json=json_body,
            )
        except httpx.HTTPError as exc:
            raise AgentCliError("connection_error", "local API request failed") from exc
        if not 200 <= response.status_code < 300:
            raise AgentCliError(
                "http_error",
                _detail_from_response(response, self.api_key),
                status_code=response.status_code,
            )
        try:
            return response.json()
        except ValueError as exc:
            raise AgentCliError("invalid_json", "local API returned invalid JSON") from exc

    @asynccontextmanager
    async def stream(self, path: str):
        stream_timeout = httpx.Timeout(
            None,
            connect=self.timeout,
            read=None,
            write=self.timeout,
            pool=self.timeout,
        )
        try:
            async with self.client.stream(
                "GET", self._url(path), timeout=stream_timeout
            ) as response:
                if not 200 <= response.status_code < 300:
                    await response.aread()
                    raise AgentCliError(
                        "http_error",
                        _detail_from_response(response, self.api_key),
                        status_code=response.status_code,
                    )
                yield response
        except AgentCliError:
            raise
        except httpx.HTTPError as exc:
            raise AgentCliError("connection_error", "local API event stream failed") from exc


def _as_object(payload: Any, command: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise AgentCliError("invalid_json", f"local API returned an invalid {command} response")
    return payload


def _read_message(args: argparse.Namespace) -> str:
    if args.text is not None:
        text = args.text
    else:
        try:
            if str(args.text_file) == "-":
                text = sys.stdin.read()
            else:
                text = args.text_file.read_text(encoding="utf-8")
        except OSError as exc:
            raise AgentCliError("input_error", "could not read message text file") from exc
    if not text or not text.strip():
        raise AgentCliError("invalid_message", "message text cannot be empty")
    if len(text) > MAX_MESSAGE_LENGTH:
        raise AgentCliError("invalid_message", "message text exceeds the 10000 character limit")
    return text


async def _run_chats(api: _Api, args: argparse.Namespace) -> dict[str, Any]:
    payload = _as_object(
        await api.request(
            "GET",
            "/v1/chats",
            params={"rows": args.limit, "archived": str(args.archived).lower()},
        ),
        "chats",
    )
    chats = payload.get("chats")
    if not isinstance(chats, list):
        raise AgentCliError("invalid_json", "local API chats response has no chats list")
    total = payload.get("total", len(chats))
    wanted = args.type.casefold()
    if wanted != "all":
        chats = [
            chat
            for chat in chats
            if isinstance(chat, dict)
            and str(chat.get("sessionType", chat.get("session_type", ""))).casefold() == wanted
        ]
    result = dict(payload)
    result["chats"] = chats
    result["total"] = total
    result["total_available"] = total
    result["returned"] = len(chats)
    result["type"] = args.type
    return result


async def _run_unread(api: _Api, args: argparse.Namespace) -> dict[str, Any]:
    params: dict[str, Any] = {
        "rows": args.limit,
        "archived": str(args.archived).lower(),
    }
    if args.type != "all":
        params["session_type"] = args.type.upper()
    payload = _as_object(await api.request("GET", "/v1/unread", params=params), "unread")
    chats = payload.get("chats")
    if not isinstance(chats, list):
        raise AgentCliError("invalid_json", "local API unread response has no chats list")
    result = dict(payload)
    result["returned"] = len(chats)
    result["type"] = args.type
    return result


async def _run_read(api: _Api, args: argparse.Namespace) -> dict[str, Any]:
    path = f"/v1/chats/{quote(args.session_id, safe='')}/read"
    return _as_object(await api.request("POST", path), "read")


async def _run_send(api: _Api, args: argparse.Namespace) -> dict[str, Any]:
    text = _read_message(args)
    payload: dict[str, Any] = {
        "text": text,
        "wait_ack": not args.no_wait,
    }
    if args.session_id is not None:
        payload["session_id"] = args.session_id
        payload["session_type"] = args.type.upper()
    else:
        payload["target"] = args.target
    if args.idempotency_key is not None:
        payload["idempotency_key"] = args.idempotency_key
    return _as_object(await api.request("POST", "/v1/messages", json_body=payload), "send")


async def _run_history(api: _Api, args: argparse.Namespace) -> dict[str, Any]:
    params: dict[str, Any] = {
        "rows": args.limit,
        "direction": args.direction,
        "session_type": args.type.upper(),
    }
    if args.min_msg_id is not None:
        params["min_msg_id"] = args.min_msg_id
    path = f"/v1/chats/{quote(args.session_id, safe='')}/messages"
    return _as_object(await api.request("GET", path, params=params), "history")


async def _run_events(api: _Api, args: argparse.Namespace, *, pretty: bool) -> None:
    timeout = args.event_timeout or args.timeout
    received = 0
    timed_out = False
    reason = "eof"
    async with api.stream("/v1/events") as response:
        try:
            async with asyncio.timeout(timeout):
                async for line in response.aiter_lines():
                    if not line or line.startswith(":") or not line.startswith("data:"):
                        continue
                    data = line[5:]
                    if data.startswith(" "):
                        data = data[1:]
                    if not data:
                        continue
                    try:
                        event = json.loads(data)
                    except ValueError as exc:
                        raise AgentCliError(
                            "invalid_sse_json", "local API event stream contained invalid JSON"
                        ) from exc
                    _write_json(event, pretty=False, secret=api.api_key)
                    received += 1
                    if args.limit and received >= args.limit:
                        reason = "limit"
                        break
        except TimeoutError:
            timed_out = True
            reason = "timeout"
    _write_json(
        {
            "summary": True,
            "received": received,
            "limit": args.limit,
            "timed_out": timed_out,
            "reason": reason,
        },
        pretty=False,
        secret=api.api_key,
    )


async def _run(
    args: argparse.Namespace, *, settings: Settings | None = None, transport=None
) -> int:
    settings = settings or _agent_settings()
    api_key = settings.api_key_value()
    async with _Api(
        _service_url(settings, args.url),
        args.timeout,
        api_key,
        transport=transport,
    ) as api:
        if args.command == "status":
            result = await api.request("GET", "/v1/status")
            _write_json(result, pretty=args.pretty, secret=api_key)
        elif args.command == "chats":
            _write_json(await _run_chats(api, args), pretty=args.pretty, secret=api_key)
        elif args.command == "unread":
            _write_json(await _run_unread(api, args), pretty=args.pretty, secret=api_key)
        elif args.command == "read":
            _write_json(await _run_read(api, args), pretty=args.pretty, secret=api_key)
        elif args.command == "send":
            _write_json(await _run_send(api, args), pretty=args.pretty, secret=api_key)
        elif args.command == "history":
            _write_json(await _run_history(api, args), pretty=args.pretty, secret=api_key)
        elif args.command == "events":
            await _run_events(api, args, pretty=args.pretty)
        else:
            raise AgentCliError("argument_error", f"unknown command: {args.command}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except AgentCliError as exc:
        _write_error(exc)
        return 1
    except KeyboardInterrupt:
        _write_error(AgentCliError("interrupted", "operation interrupted"))
        return 130
    except Exception:
        _write_error(AgentCliError("internal_error", "unexpected local CLI failure"))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
