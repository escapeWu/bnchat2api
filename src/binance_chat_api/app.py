from __future__ import annotations

import asyncio
import hmac
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .browser_bootstrap import prepare_cookie_session
from .client import BinanceChatClient
from .config import Settings
from .cookie_file import (
    MAX_COOKIE_FILE_BYTES,
    NetscapeCookieStore,
    parse_netscape_cookie_text,
    to_playwright_cookies,
)
from .exceptions import (
    ApiError,
    BinanceChatError,
    MessageAckTimeout,
    NotConnectedError,
    RateLimitedError,
    SessionError,
    SessionExpiredError,
    TargetNotFoundError,
)
from .models import (
    ChatListResponse,
    ClientStatus,
    CookieImportResponse,
    HealthStatus,
    MarkReadResponse,
    MessageListResponse,
    SendMessageRequest,
    SentMessage,
    UnreadListResponse,
)
from .protocol import ClientState, SessionType
from .session import CookieEntry, SessionFileLock, SessionStore

WEBUI_DIR = Path(__file__).with_name("webui")
COOKIE_UPLOAD_CONTENT_TYPES = frozenset(
    {
        "application/octet-stream",
        "application/x-netscape-cookies",
        "text/plain",
        "text/x-netscape-cookies",
    }
)


class Runtime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        if settings.cookie_file is not None:
            self.store: SessionStore | NetscapeCookieStore = NetscapeCookieStore(
                settings.cookie_file
            )
        else:
            self.store = SessionStore(
                settings.session_path,
                encryption_key=settings.encryption_key_value(),
            )
        self.client: BinanceChatClient | None = None
        self.load_error: str | None = None
        self.file_lock: SessionFileLock | None = None
        self._lifecycle_lock = asyncio.Lock()

    async def start(self) -> None:
        async with self._lifecycle_lock:
            await self._start_unlocked()

    async def _start_unlocked(self) -> None:
        self.load_error = None
        if self.client is not None:
            return
        if not self.store.exists():
            if isinstance(self.store, NetscapeCookieStore):
                self.load_error = f"no Netscape cookie file at {self.store.path}"
            else:
                self.load_error = (
                    f"no session file at {self.store.path}; run 'binance-chat session import-curl'"
                )
            return
        try:
            self.file_lock = SessionFileLock(self.store.path)
            self.file_lock.__enter__()
            if isinstance(self.store, NetscapeCookieStore):
                session = await prepare_cookie_session(
                    self.store,
                    headless=self.settings.cookie_browser_headless,
                    channel=self.settings.cookie_browser_channel,
                    timeout_seconds=self.settings.cookie_bootstrap_timeout_seconds,
                    user_agent=self.settings.cookie_browser_user_agent_value(),
                    attempts=self.settings.cookie_bootstrap_attempts,
                    retry_delay_seconds=(self.settings.cookie_bootstrap_retry_delay_seconds),
                )
            else:
                session = self.store.load()
            self.client = BinanceChatClient(
                session,
                session_store=self.store,
                heartbeat_seconds=self.settings.heartbeat_seconds,
                max_missed_pongs=self.settings.max_missed_pongs,
                reconnect_delay_seconds=self.settings.reconnect_delay_seconds,
                max_reconnects=self.settings.max_reconnects,
                ack_timeout_seconds=self.settings.ack_timeout_seconds,
                auth_error_codes=self.settings.parsed_auth_error_codes(),
            )
            if self.settings.auto_connect:
                await self.client.start()
        except Exception as exc:
            self.load_error = str(exc)[:500]
            if self.client:
                try:
                    await self.client.stop()
                except Exception:
                    pass
                self.client = None
            if self.file_lock:
                self.file_lock.__exit__(None, None, None)
                self.file_lock = None

    async def stop(self) -> None:
        async with self._lifecycle_lock:
            await self._stop_unlocked()

    async def _stop_unlocked(self) -> None:
        client = self.client
        self.client = None
        try:
            if client:
                await client.stop()
        finally:
            if self.file_lock:
                self.file_lock.__exit__(None, None, None)
                self.file_lock = None

    async def restart(self) -> None:
        async with self._lifecycle_lock:
            await self._stop_unlocked()
            await self._start_unlocked()

    async def replace_cookies(self, cookies: list[CookieEntry]) -> ClientStatus:
        if not isinstance(self.store, NetscapeCookieStore):
            raise SessionError("Cookie upload requires BINANCE_CHAT_COOKIE_FILE to be configured")
        # Validate all entries and require at least one active Cookie before interrupting
        # an existing connection. This also prevents replacing a working jar with an
        # expired-only export.
        to_playwright_cookies(cookies)
        async with self._lifecycle_lock:
            await self._stop_unlocked()
            try:
                self.store.save_cookies(cookies)
            except OSError as exc:
                await self._start_unlocked()
                detail = exc.strerror or type(exc).__name__
                raise SessionError(f"cannot persist Cookie file: {detail}") from exc
            except Exception:
                await self._start_unlocked()
                raise
            await self._start_unlocked()
            return self.status()

    def status(self) -> ClientStatus:
        if self.client:
            return self.client.status(session_path=str(self.store.path))
        return ClientStatus(
            state=ClientState.NO_SESSION,
            connected=False,
            last_error=self.load_error,
            session_path=str(self.store.path),
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    settings.validate_bind_security()
    runtime = Runtime(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.runtime = runtime
        await runtime.start()
        try:
            yield
        finally:
            await runtime.stop()

    application = FastAPI(
        title="Binance Square Chat API",
        version="0.5.0",
        description=(
            "Unofficial wrapper for a user-imported Binance Square browser session. "
            "Private and unstable protocol; not a Binance product."
        ),
        lifespan=lifespan,
    )
    application.mount("/assets", StaticFiles(directory=WEBUI_DIR), name="webui-assets")

    async def authorize(request: Request) -> None:
        expected = settings.api_key_value()
        if expected is None:
            return
        supplied = request.headers.get("x-api-key", "")
        if not hmac.compare_digest(expected, supplied):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid API key")

    def live_client() -> BinanceChatClient:
        if runtime.client is None:
            raise HTTPException(status_code=503, detail=runtime.load_error or "no session")
        return runtime.client

    live_client_dependency = Depends(live_client)

    @application.exception_handler(SessionExpiredError)
    async def session_expired_handler(_: Request, exc: SessionExpiredError) -> JSONResponse:
        return JSONResponse(
            status_code=401,
            content={"detail": str(exc), "state": "SESSION_EXPIRED"},
        )

    @application.exception_handler(NotConnectedError)
    async def not_connected_handler(_: Request, exc: NotConnectedError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @application.exception_handler(TargetNotFoundError)
    async def target_handler(_: Request, exc: TargetNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @application.exception_handler(MessageAckTimeout)
    async def ack_handler(_: Request, exc: MessageAckTimeout) -> JSONResponse:
        return JSONResponse(
            status_code=504,
            content={"detail": str(exc), "local_id": exc.local_id, "delivery": "unknown"},
        )

    @application.exception_handler(RateLimitedError)
    async def rate_handler(_: Request, exc: RateLimitedError) -> JSONResponse:
        headers = {}
        if exc.retry_after is not None:
            headers["Retry-After"] = str(exc.retry_after)
        return JSONResponse(status_code=429, content={"detail": str(exc)}, headers=headers)

    @application.exception_handler(ApiError)
    async def api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": str(exc), "code": exc.code})

    @application.exception_handler(SessionError)
    async def session_error_handler(_: Request, exc: SessionError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @application.exception_handler(BinanceChatError)
    async def client_error_handler(_: Request, exc: BinanceChatError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @application.get("/", include_in_schema=False)
    @application.get("/ui", include_in_schema=False)
    async def webui() -> FileResponse:
        return FileResponse(
            WEBUI_DIR / "index.html",
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": (
                    "default-src 'self'; connect-src 'self'; img-src 'self' data:; "
                    "style-src 'self' 'unsafe-inline'; script-src 'self'; object-src 'none'; "
                    "base-uri 'none'; frame-ancestors 'none'"
                ),
                "X-Content-Type-Options": "nosniff",
            },
        )

    @application.get("/healthz", response_model=HealthStatus)
    async def healthz() -> HealthStatus:
        current = runtime.status()
        return HealthStatus(state=current.state, connected=current.connected)

    @application.get("/v1/status", response_model=ClientStatus, dependencies=[Depends(authorize)])
    async def client_status() -> ClientStatus:
        return runtime.status()

    @application.post(
        "/v1/client/restart", response_model=ClientStatus, dependencies=[Depends(authorize)]
    )
    async def restart_client() -> ClientStatus:
        await runtime.restart()
        return runtime.status()

    @application.put(
        "/v1/session/cookies",
        response_model=CookieImportResponse,
        dependencies=[Depends(authorize)],
        summary="Replace the persisted Netscape Cookie jar and rebuild the session",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"text/plain": {"schema": {"type": "string", "format": "binary"}}},
            }
        },
    )
    async def import_cookies(request: Request) -> CookieImportResponse:
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type not in COOKIE_UPLOAD_CONTENT_TYPES:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="send the Netscape Cookie file as text/plain",
            )
        payload = bytearray()
        async for chunk in request.stream():
            payload.extend(chunk)
            if len(payload) > MAX_COOKIE_FILE_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail="Cookie file exceeds the 10 MiB upload limit",
                )
        try:
            text = bytes(payload).decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SessionError("Cookie file must be UTF-8 text") from exc
        cookies = parse_netscape_cookie_text(text)
        current = await runtime.replace_cookies(cookies)
        return CookieImportResponse(saved=True, cookie_count=len(cookies), status=current)

    @application.get(
        "/v1/chats", response_model=ChatListResponse, dependencies=[Depends(authorize)]
    )
    async def list_chats(
        rows: int = Query(default=20, ge=1, le=100),
        archived: bool = False,
        client: BinanceChatClient = live_client_dependency,
    ) -> ChatListResponse:
        return await client.list_chats(rows=rows, include_archived=archived)

    @application.get(
        "/v1/unread",
        response_model=UnreadListResponse,
        dependencies=[Depends(authorize)],
        summary="List server-authoritative unread chat sessions",
    )
    async def list_unread(
        rows: int = Query(default=100, ge=1, le=100),
        archived: bool = False,
        session_type: SessionType | None = None,
        client: BinanceChatClient = live_client_dependency,
    ) -> UnreadListResponse:
        return await client.list_unread(
            rows=rows,
            include_archived=archived,
            session_type=session_type,
        )

    @application.get(
        "/v1/chats/{session_id}/messages",
        response_model=MessageListResponse,
        dependencies=[Depends(authorize)],
    )
    async def list_messages(
        session_id: str,
        rows: int = Query(default=100, ge=1, le=100),
        direction: str = Query(default="down", pattern="^(up|down)$"),
        min_msg_id: str | None = None,
        session_type: SessionType = SessionType.PRIVATE,
        client: BinanceChatClient = live_client_dependency,
    ) -> MessageListResponse:
        return await client.list_messages(
            session_id,
            rows=rows,
            direction=direction,
            min_msg_id=min_msg_id,
            session_type=session_type,
        )

    @application.post(
        "/v1/chats/{session_id}/read",
        response_model=MarkReadResponse,
        dependencies=[Depends(authorize)],
        summary="Mark a chat read after the caller has processed its messages",
    )
    async def mark_chat_read(
        session_id: str,
        client: BinanceChatClient = live_client_dependency,
    ) -> MarkReadResponse:
        result = await client.mark_message_read(session_id)
        return MarkReadResponse(session_id=session_id, result=result)

    @application.post("/v1/messages", response_model=SentMessage, dependencies=[Depends(authorize)])
    async def send_message(
        request: SendMessageRequest,
        client: BinanceChatClient = live_client_dependency,
    ) -> SentMessage:
        session_id = request.session_id
        session_type = request.session_type
        if request.target:
            session_id, session_type = await client.resolve_target(request.target)
        assert session_id is not None
        return await client.send_text(
            session_id,
            request.text,
            session_type=session_type,
            wait_ack=request.wait_ack,
            local_id=request.idempotency_key,
        )

    @application.get("/v1/events", dependencies=[Depends(authorize)])
    async def stream_events(
        request: Request,
        client: BinanceChatClient = live_client_dependency,
    ) -> StreamingResponse:
        async def generate() -> AsyncIterator[str]:
            async with client.events.subscribe() as queue:
                while not await request.is_disconnected():
                    try:
                        event: dict[str, Any] = await asyncio.wait_for(queue.get(), timeout=15)
                        yield (
                            "event: message\ndata: "
                            + json.dumps(event, ensure_ascii=False, separators=(",", ":"))
                            + "\n\n"
                        )
                    except TimeoutError:
                        yield ": heartbeat\n\n"

        return StreamingResponse(generate(), media_type="text/event-stream")

    return application


app = create_app()
