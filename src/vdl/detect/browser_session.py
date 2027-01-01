"""Chromium 을 여는 방법과 로그인 프로필 관리.

로그인은 사용자가 창에서 직접 한다. vdl 은 비밀번호를 묻지도 저장하지도
않고, 로그인 뒤 브라우저가 가진 쿠키만 전용 프로필 폴더에 남긴다.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import weakref
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from ..config import Config
from ..cookies import Cookie, from_playwright, load_cookie_file, to_playwright
from ..errors import BrowserUnavailableError, ConfigError, DetectionError
from ..paths import profile_dir

_VIEWPORT = {"width": 1366, "height": 768}
_SESSION_FILE = "vdl-session.json"
_LOGIN_POLL = 0.5

# 프로필 하나를 두 브라우저가 동시에 열 수 없다. 이벤트 루프마다 잠금을 둔다.
_profile_locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _profile_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    return _profile_locks.setdefault(loop, asyncio.Lock())


def has_saved_login() -> bool:
    folder = profile_dir()
    return folder.is_dir() and any(folder.iterdir())


def forget_login() -> bool:
    """저장한 로그인 세션을 지운다. 지울 것이 없었으면 False."""
    folder = profile_dir()
    if not folder.exists():
        return False
    try:
        shutil.rmtree(folder)
    except OSError as exc:
        raise ConfigError(
            "로그인 정보를 지우지 못했습니다.",
            hint=f"로그인 창이 열려 있으면 닫고 다시 시도하세요. ({exc})",
        ) from exc
    return True


def _require_playwright():
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise BrowserUnavailableError(
            "playwright 가 설치되어 있지 않습니다.",
            hint="pip install playwright && python -m playwright install chromium",
        ) from exc
    return async_playwright


def _launch_failure(exc: Exception, profile: bool) -> BrowserUnavailableError:
    if "Executable doesn't exist" in str(exc):
        hint = "python -m playwright install chromium 을 실행하세요."
    elif profile:
        hint = "로그인 창이나 다른 vdl 이 같은 프로필을 쓰고 있으면 닫아주세요."
    else:
        hint = str(exc).splitlines()[0]
    return BrowserUnavailableError("Chromium 을 실행할 수 없습니다.", hint=hint)


@asynccontextmanager
async def open_context(config: Config) -> AsyncIterator[object]:
    """설정에 맞는 브라우저 컨텍스트를 열고, 끝나면 반드시 닫는다."""
    if config.use_profile:
        async with _profile_lock(), _persistent(config, config.headed) as context:
            yield context
        return

    async with _require_playwright()() as pw:
        try:
            browser = await pw.chromium.launch(headless=not config.headed)
        except Exception as exc:
            raise _launch_failure(exc, profile=False) from exc
        try:
            context = await browser.new_context(
                user_agent=config.user_agent,
                ignore_https_errors=not config.verify_tls,
                viewport=_VIEWPORT,
            )
            await _add_file_cookies(context, config)
            yield context
        finally:
            await browser.close()


@asynccontextmanager
async def _persistent(config: Config, headed: bool) -> AsyncIterator[object]:
    folder = profile_dir()
    folder.mkdir(parents=True, exist_ok=True)
    async with _require_playwright()() as pw:
        try:
            context = await pw.chromium.launch_persistent_context(
                str(folder),
                headless=not headed,
                user_agent=config.user_agent,
                ignore_https_errors=not config.verify_tls,
                viewport=_VIEWPORT,
            )
        except Exception as exc:
            raise _launch_failure(exc, profile=True) from exc
        try:
            await _restore_session_cookies(context)
            await _add_file_cookies(context, config)
            yield context
        finally:
            await context.close()


async def saved_cookies(config: Config) -> tuple[Cookie, ...]:
    """로그인 프로필에 저장된 쿠키를 읽는다."""
    async with _profile_lock(), _persistent(config, headed=False) as context:
        return from_playwright(await context.cookies())


async def _add_file_cookies(context, config: Config) -> None:
    if config.cookies_file:
        await context.add_cookies(to_playwright(load_cookie_file(config.cookies_file)))


async def login(url: str, config: Config) -> None:
    """로그인 창을 띄우고 사용자가 닫을 때까지 기다린다."""
    async with _profile_lock(), _persistent(config, headed=True) as context:
        page = context.pages[0] if context.pages else await context.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded")
        except Exception as exc:
            if context.pages:  # 창이 그대로인데 실패했다면 주소 문제다
                raise DetectionError(
                    f"로그인 페이지를 열지 못했습니다: {url}",
                    hint=str(exc).splitlines()[0],
                ) from exc
        _save_session_cookies(await _cookies_until_closed(context))


async def _cookies_until_closed(context) -> list[dict]:
    """창이 닫히기 직전의 쿠키를 돌려준다. 닫힌 뒤에는 읽을 수 없다."""
    latest: list[dict] = []
    while context.pages:
        try:
            latest = await context.cookies()
        except Exception:
            break  # 읽는 사이에 창이 닫혔다
        await asyncio.sleep(_LOGIN_POLL)
    return latest


def _session_file() -> Path:
    return profile_dir() / _SESSION_FILE


def _save_session_cookies(cookies: list[dict]) -> None:
    """만료일 없는 쿠키만 따로 남긴다. Chromium 은 창을 닫으면 버린다."""
    kept = [c for c in cookies if c.get("expires", -1) in (-1, None)]
    _session_file().write_text(json.dumps(kept), encoding="utf-8")


async def _restore_session_cookies(context) -> None:
    try:
        saved = json.loads(_session_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, ValueError) as exc:
        raise ConfigError(
            "저장된 로그인 세션을 읽을 수 없습니다.",
            hint="vdl --forget-login 후 다시 로그인하세요.",
        ) from exc
    if saved:
        await context.add_cookies(saved)
