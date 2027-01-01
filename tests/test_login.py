"""로그인 세션과 쿠키 파일 테스트 (실제 Chromium, 창은 띄우지 않는다)."""

from __future__ import annotations

import asyncio

import pytest

from vdl.config import Config
from vdl.detect import browser_session
from vdl.detect.browser_session import forget_login, has_saved_login, login
from vdl.detect.browser_sniff import sniff_page
from vdl.detect.orchestrator import detect
from vdl.http_client import open_client

from .local_server import serve

HTML = "text/html; charset=utf-8"


def members_only(handler):
    if "session=ok" in (handler.headers.get("cookie") or ""):
        return 200, HTML, b"<html><script>fetch('/v/x.m3u8')</script></html>"
    return 200, HTML, b"<html>login required</html>"


ROUTES = {
    "/watch": members_only,
    "/login": (200, HTML, b"<html><script>document.cookie='session=ok;path=/'</script></html>"),
    "/v/x.m3u8": (200, "application/vnd.apple.mpegurl", b"#EXTM3U\n"),
}


@pytest.fixture
def config(tmp_path):
    return Config.create(output_dir=tmp_path, browser_wait=2)


@pytest.fixture
def login_without_window(monkeypatch):
    """창 대신 headless 로 열고, 잠시 뒤 사용자가 닫은 것처럼 만든다."""
    original = browser_session._persistent

    def hidden(config, headed):
        manager = original(config, headed=False)
        if not headed:
            return manager

        class Closing:
            async def __aenter__(self):
                context = await manager.__aenter__()

                async def close_pages():
                    await asyncio.sleep(2)
                    for page in context.pages:
                        await page.close()

                self._task = asyncio.create_task(close_pages())
                return context

            async def __aexit__(self, *exc):
                self._task.cancel()
                return await manager.__aexit__(*exc)

        return Closing()

    monkeypatch.setattr(browser_session, "_persistent", hidden)


async def test_session_cookie_survives_closing_the_login_window(
    config, login_without_window
):
    assert has_saved_login() is False
    with serve(ROUTES) as (base, _):
        await login(f"{base}/login", config)
        assert has_saved_login() is True

        logged_in = config.with_overrides(use_profile=True)
        async with open_client(logged_in) as client:
            result = await detect(f"{base}/watch", client, logged_in)
        assert [s.url for s in result.sources] == [f"{base}/v/x.m3u8"]

        # 매니페스트 주소를 바로 넣어도 로그인 쿠키가 따라간다
        async with open_client(logged_in) as client:
            direct = await detect(f"{base}/v/x.m3u8", client, logged_in)
        headers = direct.best.context.headers_for(f"{base}/v/x.m3u8")
        assert headers["cookie"] == "session=ok"

    assert forget_login() is True
    assert has_saved_login() is False


async def test_cookie_file_is_used_by_browser(config, tmp_path):
    jar = tmp_path / "cookies.txt"
    jar.write_text(
        "# Netscape HTTP Cookie File\n127.0.0.1\tFALSE\t/\tFALSE\t0\tsession\tok\n"
    )
    with serve(ROUTES) as (base, _):
        without = await sniff_page(f"{base}/watch", config)
        with_file = await sniff_page(
            f"{base}/watch", config.with_overrides(cookies_file=str(jar))
        )
    assert without.sources == ()
    assert len(with_file.sources) == 1
