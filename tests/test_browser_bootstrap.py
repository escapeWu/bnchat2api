from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from conftest import make_session

import binance_chat_api.browser_bootstrap as bootstrap_module
from binance_chat_api.config import Settings
from binance_chat_api.exceptions import (
    BrowserBootstrapTimeoutError,
    BrowserBootstrapTransientError,
    SessionError,
    SessionExpiredError,
)


def test_bundled_browser_channel_uses_playwright_chromium():
    assert bootstrap_module._playwright_channel("bundled") is None
    assert bootstrap_module._playwright_channel("playwright") is None
    assert bootstrap_module._playwright_channel("chrome") == "chrome"


@pytest.mark.asyncio
async def test_bootstrap_retries_one_transient_timeout(monkeypatch):
    calls = 0

    async def fake_once(*_, **__):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise BrowserBootstrapTimeoutError("request capture", 1)
        return make_session()

    monkeypatch.setattr(bootstrap_module, "_bootstrap_cookie_session_once", fake_once)

    result = await bootstrap_module.bootstrap_cookie_session(
        object(), attempts=2, retry_delay_seconds=0
    )

    assert result.headers["clienttype"] == "web"
    assert calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        SessionExpiredError("rejected"),
        SessionError("invalid browser headers"),
    ],
)
async def test_bootstrap_does_not_retry_deterministic_errors(monkeypatch, error):
    calls = 0

    async def fake_once(*_, **__):
        nonlocal calls
        calls += 1
        raise error

    monkeypatch.setattr(bootstrap_module, "_bootstrap_cookie_session_once", fake_once)

    with pytest.raises(type(error), match=str(error)):
        await bootstrap_module.bootstrap_cookie_session(object(), attempts=2, retry_delay_seconds=0)
    assert calls == 1


@pytest.mark.asyncio
async def test_bootstrap_reports_exhausted_attempts(monkeypatch):
    calls = 0

    async def fake_once(*_, **__):
        nonlocal calls
        calls += 1
        raise BrowserBootstrapTimeoutError("navigation", 1)

    monkeypatch.setattr(bootstrap_module, "_bootstrap_cookie_session_once", fake_once)

    with pytest.raises(BrowserBootstrapTransientError, match="after 2 attempts"):
        await bootstrap_module.bootstrap_cookie_session(object(), attempts=2, retry_delay_seconds=0)
    assert calls == 2


@pytest.mark.asyncio
async def test_configured_cookie_client_uses_remembered_path(tmp_path, monkeypatch):
    cookie_file = tmp_path / "cookies.txt"
    observed = None

    @asynccontextmanager
    async def fake_cookie_client(path, **_):
        nonlocal observed
        observed = path
        yield "client"

    monkeypatch.setattr(bootstrap_module, "cookie_client", fake_cookie_client)
    settings = Settings(cookie_file=cookie_file, _env_file=None)

    async with bootstrap_module.configured_cookie_client(settings) as client:
        assert client == "client"

    assert observed == cookie_file
