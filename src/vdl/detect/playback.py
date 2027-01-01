"""페이지의 영상을 재생시키는 동작.

많은 플레이어가 재생을 누르기 전에는 매니페스트를 요청하지 않는다. 플레이어는
iframe 안에 있는 경우가 많아 안쪽 프레임부터 살핀다. 바깥 페이지의 '다시보기'
같은 링크를 먼저 누르면 다른 페이지로 가버리기 때문이기도 하다.
"""

from __future__ import annotations

from typing import Callable

from .patterns import is_likely_noise

# 재생 컨트롤로 흔히 쓰이는 선택자들. 위에서부터 하나씩 눌러본다.
# video 엘리먼트 클릭은 효과가 없는 경우가 많아 맨 뒤에 둔다.
_PLAY_SELECTORS = (
    "button[aria-label*='재생']",
    "button[aria-label*='Play' i]",
    "button[title*='재생']",
    "button[title*='Play' i]",
    ".vjs-big-play-button",
    ".jw-icon-playback",
    ".jw-icon-display",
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

_SETTLE_MS = 1200

_PLAY_SCRIPT = """() => {
    document.querySelectorAll('video').forEach(v => {
        v.muted = true;
        const p = v.play();
        if (p && p.catch) p.catch(() => {});
    });
}"""


async def _click_if_present(locator) -> bool:
    """존재하면 클릭한다. 사라졌거나 가려진 요소는 건너뛴다."""
    try:
        if await locator.count() == 0:
            return False
        await locator.first.click(timeout=1500, force=True)
        return True
    except Exception:
        return False


def _candidate_frames(page) -> list:
    """안쪽 프레임 먼저, 본문 페이지는 마지막. 광고 프레임은 뺀다."""
    inner = [
        frame
        for frame in page.frames
        if frame is not page.main_frame
        and frame.url.startswith("http")
        and not is_likely_noise(frame.url)
    ]
    return [*inner, page.main_frame]


async def start_playback(page, is_done: Callable[[], bool]) -> None:
    """매니페스트가 보일 때까지 여러 방법으로 재생을 시도한다."""
    frames = _candidate_frames(page)
    for frame in frames:
        try:
            await frame.evaluate(_PLAY_SCRIPT)
        except Exception:
            continue  # 그 사이 사라진 프레임

    await page.wait_for_timeout(600)
    for frame in frames:
        if is_done() or await _press_play(page, frame, is_done):
            return


async def _press_play(page, frame, is_done: Callable[[], bool]) -> bool:
    by_text = [
        f"button:has-text('{text}'), a:has-text('{text}'), "
        f"[role='button']:has-text('{text}')"
        for text in _PLAY_TEXTS
    ]
    for selector in (*by_text, *_PLAY_SELECTORS):
        if await _click_if_present(frame.locator(selector)):
            await page.wait_for_timeout(_SETTLE_MS)
            if is_done():
                return True
    return False
