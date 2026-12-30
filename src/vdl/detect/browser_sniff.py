"""Playwright 기반 네트워크 스니퍼.

스트리밍 주소는 대부분 HTML 에 없고 JS 가 실행될 때 요청된다.
그래서 진짜 브라우저를 띄워놓고 오가는 요청을 엿듣는다 — 매장에서
직원이 창고에 뭘 가지러 가는지 따라가 보는 것과 같다.

중요한 건 주소만이 아니라 **그 요청이 달고 간 헤더**다. Referer/Cookie 가
빠지면 같은 주소로도 403 이 난다. 그래서 요청 헤더를 통째로 보관한다.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from ..config import Config
from ..errors import BrowserUnavailableError, DetectionError
from ..models import DiscoveryMethod, MediaSource, RequestContext
from .patterns import classify_content_type, classify_url, is_likely_noise

# 재생 컨트롤로 흔히 쓰이는 선택자들. 위에서부터 하나씩 눌러본다.
# video 엘리먼트 클릭은 효과가 없는 경우가 많아 맨 뒤에 둔다.
_PLAY_SELECTORS = (
    "button[aria-label*='재생']",
    "button[aria-label*='Play' i]",
    "button[title*='재생']",
    "button[title*='Play' i]",
    ".vjs-big-play-button",
    ".jw-icon-playback",
    ".plyr__control--overlaid",
    ".ytp-large-play-button",
    "[class*='play-button']",
    "[class*='playButton']",
    "[class*='play_button']",
    "[id*='play']",
    "[class*='btn-play']",
    "[data-testid*='play']",
    "video",
)

# 버튼 안의 글자로 찾는 경우. aria-label 도 class 도 없는 평범한 버튼을 잡는다.
_PLAY_TEXTS = ("재생", "play", "시청", "바로보기", "보기", "시작")

_NAV_ERROR_HINTS = {
    "net::ERR_NAME_NOT_RESOLVED": "주소의 도메인을 찾을 수 없습니다.",
    "net::ERR_CONNECTION_REFUSED": "서버가 연결을 거부했습니다.",
    "net::ERR_CERT": "TLS 인증서 문제로 접속하지 못했습니다.",
    "Timeout": "페이지가 제한 시간 안에 열리지 않았습니다.",
}


@dataclass(frozen=True, slots=True)
class SniffResult:
    """브라우저로 페이지를 열어 관찰한 결과."""

    sources: tuple[MediaSource, ...]
    title: str | None
    final_url: str


def _describe_nav_error(message: str) -> str | None:
    for marker, hint in _NAV_ERROR_HINTS.items():
        if marker in message:
            return hint
    return None


async def _click_if_present(page, locator) -> bool:
    """존재하면 클릭한다. 실패는 조용히 무시하고 False 를 돌려준다."""
    try:
        if await locator.count() == 0:
            return False
        await locator.first.click(timeout=1500, force=True)
        return True
    except Exception:
        return False


async def _try_start_playback(page, is_done) -> None:
    """재생을 유도한다. 실패해도 조용히 넘어간다.

    많은 플레이어가 사용자가 재생을 누르기 전에는 매니페스트를 요청하지 않는다.
    한 번 클릭했다고 멈추지 않는다 — 클릭이 헛방일 수 있으므로 매니페스트가
    실제로 보일 때까지 여러 방법을 차례로 시도한다.
    """
    # 1) video 엘리먼트에 직접 play() 요청
    try:
        await page.evaluate(
            """() => {
                document.querySelectorAll('video').forEach(v => {
                    v.muted = true;
                    const p = v.play();
                    if (p && p.catch) p.catch(() => {});
                });
            }"""
        )
    except Exception:
        pass

    await page.wait_for_timeout(600)
    if is_done():
        return

    # 2) 버튼 안의 글자로 찾기 — aria-label 도 class 도 없는 평범한 버튼용
    for text in _PLAY_TEXTS:
        locator = page.locator(
            f"button:has-text('{text}'), a:has-text('{text}'), "
            f"[role='button']:has-text('{text}')"
        )
        if await _click_if_present(page, locator):
            await page.wait_for_timeout(1200)
            if is_done():
                return

    # 3) 알려진 플레이어 선택자
    for selector in _PLAY_SELECTORS:
        if await _click_if_present(page, page.locator(selector)):
            await page.wait_for_timeout(1200)
            if is_done():
                return


async def _collect(page_url: str, config: Config) -> SniffResult:
    """실제 스니핑 본체. Playwright 컨텍스트 안에서만 호출된다."""
    from playwright.async_api import async_playwright

    found: dict[str, MediaSource] = {}

    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(headless=not config.headed)
        except Exception as exc:
            raise BrowserUnavailableError(
                "Chromium 을 실행할 수 없습니다.",
                hint="python -m playwright install chromium 을 실행하세요.",
            ) from exc

        context = await browser.new_context(
            user_agent=config.user_agent,
            ignore_https_errors=not config.verify_tls,
            viewport={"width": 1366, "height": 768},
        )
        page = await context.new_page()

        async def on_response(response) -> None:
            url = response.url
            if url in found or is_likely_noise(url):
                return

            content_type = response.headers.get("content-type")
            kind = classify_url(url) or classify_content_type(content_type)
            if kind is None:
                return

            try:
                headers = await response.request.all_headers()
            except Exception:
                headers = dict(response.request.headers)

            raw_length = response.headers.get("content-length")
            try:
                content_length = int(raw_length) if raw_length else None
            except ValueError:
                content_length = None

            found[url] = MediaSource(
                url=url,
                kind=kind,
                context=RequestContext(headers=headers, page_url=page.url),
                found_by=DiscoveryMethod.BROWSER,
                content_type=content_type,
                content_length=content_length,
            )

        page.on("response", lambda r: asyncio.ensure_future(on_response(r)))

        try:
            await page.goto(
                page_url,
                wait_until="domcontentloaded",
                timeout=int(config.timeout * 1000),
            )
        except Exception as exc:
            await browser.close()
            message = str(exc)
            raise DetectionError(
                f"페이지를 열지 못했습니다: {page_url}",
                hint=_describe_nav_error(message) or message.splitlines()[0],
            ) from exc

        # 자동 재생되는 사이트를 위해 먼저 잠깐 기다린다
        await page.wait_for_timeout(1500)

        if not found:
            await _try_start_playback(page, lambda: bool(found))

        # 재생이 시작되고 매니페스트가 오갈 시간을 준다
        deadline = config.browser_wait
        waited = 0.0
        step = 0.5
        while waited < deadline:
            if found and waited >= 2.0:
                break
            await page.wait_for_timeout(int(step * 1000))
            waited += step

        title = await page.title()
        final_url = page.url
        await browser.close()

    sources = sorted(found.values(), key=lambda s: s.score, reverse=True)
    return SniffResult(
        sources=tuple(sources),
        title=title.strip() or None if title else None,
        final_url=final_url,
    )


async def sniff_page(page_url: str, config: Config) -> SniffResult:
    """브라우저로 페이지를 열어 스트리밍 소스를 찾는다."""
    try:
        import playwright  # noqa: F401
    except ImportError as exc:
        raise BrowserUnavailableError(
            "playwright 가 설치되어 있지 않습니다.",
            hint="pip install playwright && python -m playwright install chromium",
        ) from exc

    return await _collect(page_url, config)
