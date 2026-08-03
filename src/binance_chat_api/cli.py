from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import uvicorn

from .browser_bootstrap import prepare_cookie_session
from .client import BinanceChatClient
from .config import Settings, save_cookie_file_setting
from .cookie_file import NetscapeCookieStore
from .session import (
    BinanceSession,
    SessionFileLock,
    SessionStore,
    generate_fernet_key,
    import_curl,
    import_fetch,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="binance-chat")
    commands = parser.add_subparsers(dest="command", required=True)

    setup = commands.add_parser(
        "setup",
        help="provide a cookies.txt once; validate it and remember its path",
    )
    setup.add_argument("cookie_file", type=Path, help="Netscape cookies.txt exported from Binance")
    setup.add_argument(
        "--headed", action="store_true", help="show Chrome if browser bootstrap is needed"
    )

    start = commands.add_parser(
        "start",
        help="first run: provide cookies.txt; later runs need no arguments",
    )
    start.add_argument(
        "cookie_file",
        type=Path,
        nargs="?",
        help="one-time Netscape cookies.txt input",
    )
    start.add_argument("--host")
    start.add_argument("--port", type=int)
    start.add_argument(
        "--headed", action="store_true", help="show Chrome if browser bootstrap is needed"
    )

    session = commands.add_parser("session", help="manage an imported browser session")
    session_commands = session.add_subparsers(dest="session_command", required=True)

    import_command = session_commands.add_parser(
        "import-curl", help="import DevTools Copy-as-cURL from stdin or a file"
    )
    import_command.add_argument("--file", type=Path, help="read cURL from this local file")
    import_command.add_argument("--path", type=Path, help="session output path")
    import_command.add_argument("--note")

    import_fetch_command = session_commands.add_parser(
        "import-fetch",
        help="combine DevTools Copy-as-fetch headers with a Netscape cookie file",
    )
    import_fetch_command.add_argument(
        "--cookie-file", type=Path, required=True, help="Netscape cookie file to update"
    )
    import_fetch_command.add_argument(
        "--file", type=Path, help="read Copy-as-fetch from this local file"
    )
    import_fetch_command.add_argument("--note")

    refresh_command = session_commands.add_parser(
        "refresh-cookies",
        help="briefly open Chrome to validate and enrich a Netscape cookie file",
    )
    refresh_command.add_argument("--cookie-file", type=Path, required=True)
    refresh_command.add_argument(
        "--headed", action="store_true", help="show the temporary Chrome window"
    )

    show_command = session_commands.add_parser("show", help="show redacted session metadata")
    show_source = show_command.add_mutually_exclusive_group()
    show_source.add_argument("--path", type=Path)
    show_source.add_argument("--cookie-file", type=Path)

    session_commands.add_parser("generate-key", help="generate an optional Fernet key")

    serve = commands.add_parser("serve", help="run the FastAPI service")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    serve.add_argument("--cookie-file", type=Path)

    diagnose = commands.add_parser("diagnose", help="verify the session without sending a message")
    diagnose_source = diagnose.add_mutually_exclusive_group()
    diagnose_source.add_argument("--path", type=Path)
    diagnose_source.add_argument("--cookie-file", type=Path)
    diagnose.add_argument(
        "--headed", action="store_true", help="show Chrome if cookie bootstrap is needed"
    )

    return parser


def _session_store(settings: Settings, path: Path | None) -> SessionStore:
    return SessionStore(
        path or settings.session_path,
        encryption_key=settings.encryption_key_value(),
    )


def _read_input(path: Path | None, prompt: str) -> str:
    if path:
        return path.read_text(encoding="utf-8")
    if sys.stdin.isatty():
        print(prompt, file=sys.stderr)
    return sys.stdin.read()


def _client(settings: Settings, session, store) -> BinanceChatClient:
    return BinanceChatClient(
        session,
        session_store=store,
        heartbeat_seconds=settings.heartbeat_seconds,
        max_missed_pongs=settings.max_missed_pongs,
        reconnect_delay_seconds=settings.reconnect_delay_seconds,
        max_reconnects=settings.max_reconnects,
        ack_timeout_seconds=settings.ack_timeout_seconds,
        auth_error_codes=settings.parsed_auth_error_codes(),
    )


async def _prepare_cookie_store(
    settings: Settings,
    store: NetscapeCookieStore,
    *,
    force_browser: bool,
    headed: bool,
) -> BinanceSession:
    return await prepare_cookie_session(
        store,
        force_browser=force_browser,
        headless=False if headed else settings.cookie_browser_headless,
        channel=settings.cookie_browser_channel,
        timeout_seconds=settings.cookie_bootstrap_timeout_seconds,
        user_agent=settings.cookie_browser_user_agent_value(),
        attempts=settings.cookie_bootstrap_attempts,
        retry_delay_seconds=settings.cookie_bootstrap_retry_delay_seconds,
    )


async def _diagnose(
    settings: Settings,
    path: Path | None,
    cookie_file: Path | None,
    *,
    headed: bool,
) -> None:
    configured_cookie_file = settings.cookie_file if path is None else None
    active_cookie_file = cookie_file or configured_cookie_file
    if active_cookie_file is not None:
        store: SessionStore | NetscapeCookieStore = NetscapeCookieStore(active_cookie_file)
    else:
        store = _session_store(settings, path)

    with SessionFileLock(store.path):
        if isinstance(store, NetscapeCookieStore):
            session = await _prepare_cookie_store(
                settings,
                store,
                force_browser=False,
                headed=headed,
            )
        else:
            session = store.load()
        client = _client(settings, session, store)
        try:
            await client.start()
            await client.wait_until_connected(timeout=20)
            profile = await client.get_my_profile()
            chats = await client.list_chats(rows=20)
            print(
                json.dumps(
                    {
                        "connected": True,
                        "uid": session.uid,
                        "profile_present": bool(profile),
                        "chat_count": len(chats.chats),
                        "total": chats.total,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        finally:
            await client.stop()


def _setup_once(
    settings: Settings,
    cookie_file: Path,
    *,
    headed: bool,
) -> tuple[NetscapeCookieStore, BinanceSession, Path]:
    store = NetscapeCookieStore(cookie_file)
    with SessionFileLock(store.path):
        prepared = asyncio.run(
            _prepare_cookie_store(
                settings,
                store,
                force_browser=False,
                headed=headed,
            )
        )
    config_path = save_cookie_file_setting(store.path)
    return store, prepared, config_path


def _print_setup_result(
    store: NetscapeCookieStore,
    prepared: BinanceSession,
    config_path: Path,
) -> None:
    print(
        json.dumps(
            {
                "configured": True,
                "cookie_file": str(store.path),
                "config_file": str(config_path),
                "next_command": "binance-chat start",
                **prepared.redacted_metadata(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def _run_server(
    settings: Settings,
    *,
    host: str | None,
    port: int | None,
    cookie_file: Path | None = None,
) -> None:
    if host:
        settings.host = host
    if port:
        settings.port = port
    if cookie_file:
        settings.cookie_file = cookie_file.expanduser().resolve()
    settings.validate_bind_security()
    os.environ["BINANCE_CHAT_HOST"] = settings.host
    os.environ["BINANCE_CHAT_PORT"] = str(settings.port)
    if settings.cookie_file is not None:
        os.environ["BINANCE_CHAT_COOKIE_FILE"] = str(settings.cookie_file)
    uvicorn.run(
        "binance_chat_api.app:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    settings = Settings()

    if args.command == "setup":
        store, prepared, config_path = _setup_once(settings, args.cookie_file, headed=args.headed)
        _print_setup_result(store, prepared, config_path)
        return

    if args.command == "start":
        if args.cookie_file is not None:
            store, prepared, config_path = _setup_once(
                settings, args.cookie_file, headed=args.headed
            )
            settings.cookie_file = store.path
            _print_setup_result(store, prepared, config_path)
        elif settings.cookie_file is None:
            raise SystemExit(
                "no Cookie file is configured; first run: binance-chat start /path/to/cookies.txt"
            )
        _run_server(settings, host=args.host, port=args.port)
        return

    if args.command == "session" and args.session_command == "generate-key":
        print(generate_fernet_key())
        return

    if args.command == "session" and args.session_command == "import-curl":
        store = _session_store(settings, args.path)
        curl_text = _read_input(
            args.file,
            "Paste the complete DevTools Copy-as-cURL command, then press Ctrl-D:",
        )
        imported = import_curl(curl_text, note=args.note)
        with SessionFileLock(store.path):
            store.save(imported)
        print(
            json.dumps(
                {"saved": str(store.path), **imported.redacted_metadata()},
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if args.command == "session" and args.session_command == "import-fetch":
        store = NetscapeCookieStore(args.cookie_file)
        fetch_text = _read_input(
            args.file,
            "Paste the complete DevTools Copy-as-fetch statement, then press Ctrl-D:",
        )
        with SessionFileLock(store.path):
            imported = import_fetch(fetch_text, store.load_cookies(), note=args.note)
            store.save(imported)
        print(
            json.dumps(
                {"saved": str(store.path), **imported.redacted_metadata()},
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if args.command == "session" and args.session_command == "refresh-cookies":
        store = NetscapeCookieStore(args.cookie_file)
        with SessionFileLock(store.path):
            refreshed = asyncio.run(
                _prepare_cookie_store(
                    settings,
                    store,
                    force_browser=True,
                    headed=args.headed,
                )
            )
        print(
            json.dumps(
                {"saved": str(store.path), **refreshed.redacted_metadata()},
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if args.command == "session" and args.session_command == "show":
        configured_cookie_file = settings.cookie_file if args.path is None else None
        cookie_file = args.cookie_file or configured_cookie_file
        if cookie_file is not None:
            metadata = (
                NetscapeCookieStore(cookie_file)
                .load_session(allow_incomplete=True)
                .redacted_metadata()
            )
        else:
            metadata = _session_store(settings, args.path).load().redacted_metadata()
        print(json.dumps(metadata, ensure_ascii=False, indent=2))
        return

    if args.command == "diagnose":
        asyncio.run(_diagnose(settings, args.path, args.cookie_file, headed=args.headed))
        return

    if args.command == "serve":
        _run_server(
            settings,
            host=args.host,
            port=args.port,
            cookie_file=args.cookie_file,
        )
        return

    raise SystemExit(2)


if __name__ == "__main__":
    main()
