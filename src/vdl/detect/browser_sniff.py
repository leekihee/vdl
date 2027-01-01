"""Playwright 기반 네트워크 스니퍼.

스트리밍 주소는 대부분 HTML 에 없고 JS 가 실행될 때 요청된다.
그래서 진짜 브라우저를 띄워놓고 오가는 요청을 엿듣는다 — 매장에서
직원이 창고에 뭘 가지러 가는지 따라가 보는 것과 같다.

중요한 건 주소만이 아니라 **그 요청이 달고 간 헤더**다. Referer/Cookie 가
빠지면 같은 주소로도 403 이 난다. 그래서 요청 헤더를 통째로 보관한다.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, replace

from ..config import Config
from ..cookies import Cookie, from_playwright
from ..errors import DetectionError
from ..models import (
    DiscoveryMethod,
    MediaKind,
    MediaSource,
    RequestContext,
    SubtitleTrack,
)
from .browser_session import open_context
from .patterns import (
    classify_content_type,
    classify_url,
    is_likely_noise,
    sniff_manifest,
)
from .playback import start_playback

# 확장자가 없는 매니페스트가 흔히 달고 오는 형식들
_OPAQUE_TYPES = frozenset(
    {"", "application/octet-stream", "binary/octet-stream", "text/plain",
     "application/xml", "text/xml"}
)
_MAX_MANIFEST_BYTES = 5_000_000
_SEGMENT_PATH_RE = re.compile(r"\.(?:ts|m4s|aac|key|bin|wasm|js|css)(?:$|\?)", re.I)

_NAV_ERROR_HINTS = {
    "net::ERR_NAME_NOT_RESOLVED": "주소의 도메인을 찾을 수 없습니다.",
    "net::ERR_CONNECTION_REFUSED": "서버가 연결을 거부했습니다.",
    "net::ERR_CERT": "TLS 인증서 문제로 접속하지 못했습니다.",
    "Timeout": "페이지가 제한 시간 안에 열리지 않았습니다.",
}

_TRACKS_SCRIPT = """() => [...document.querySelectorAll('track')]
    .filter(t => t.src && ['subtitles', 'captions'].includes(t.kind))
    .map(t => ({url: t.src, language: t.srclang, name: t.label, def: t.default}))"""


@dataclass(frozen=True, slots=True)
class SniffResult:
    """브라우저로 페이지를 열어 관찰한 결과."""

    sources: tuple[MediaSource, ...]
    title: str | None
    final_url: str
    subtitles: tuple[SubtitleTrack, ...] = ()
    html: str = ""
    cookies: tuple[Cookie, ...] = ()


def _describe_nav_error(message: str) -> str | None:
    for marker, hint in _NAV_ERROR_HINTS.items():
        if marker in message:
            return hint
    return None


def _total_size(headers: dict[str, str]) -> int | None:
    """응답이 일부분(206)이면 content-range 에서 전체 크기를 읽는다."""
    raw = headers.get("content-range", "").rpartition("/")[2]
    if not raw:
        raw = headers.get("content-length", "")
    return int(raw) if raw.isdigit() else None


async def _classify(response) -> MediaKind | None:
    """주소 -> 형식 -> 본문 순으로 미디어인지 판정한다."""
    content_type = response.headers.get("content-type")
    kind = classify_url(response.url) or classify_content_type(content_type)
    if kind is not None:
        return kind

    base = (content_type or "").split(";", 1)[0].strip().lower()
    size = response.headers.get("content-length", "")
    if (
        base not in _OPAQUE_TYPES
        or response.request.resource_type not in {"xhr", "fetch", "media"}
        or _SEGMENT_PATH_RE.search(response.url)
        or (size.isdigit() and int(size) > _MAX_MANIFEST_BYTES)
    ):
        return None
    try:
        return sniff_manifest(await response.body())
    except Exception:
        return None  # 페이지가 닫히면 본문을 읽을 수 없다


class _Collector:
    """응답을 지켜보며 미디어 소스를 모은다."""

    def __init__(self, page) -> None:
        self._page = page
        self._found: dict[str, MediaSource] = {}
        self._tasks: set[asyncio.Task] = set()

    @property
    def has_any(self) -> bool:
        return bool(self._found)

    def on_response(self, response) -> None:
        task = asyncio.ensure_future(self._inspect(response))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def settle(self) -> None:
        """검사 중이던 응답을 마무리한다."""
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=3)

    async def _inspect(self, response) -> None:
        url = response.url
        if response.status >= 400 or url in self._found or is_likely_noise(url):
            return
        kind = await _classify(response)
        if kind is None:
            return
        try:
            headers = await response.request.all_headers()
        except Exception:
            headers = dict(response.request.headers)

        self._found.setdefault(
            url,
            MediaSource(
                url=url,
                kind=kind,
                context=RequestContext(
                    headers=headers, page_url=self._page.url, origin_url=url
                ),
                found_by=DiscoveryMethod.BROWSER,
                content_type=response.headers.get("content-type"),
                content_length=_total_size(response.headers),
            ),
        )

    def results(self, cookies) -> tuple[MediaSource, ...]:
        """점수순 목록. 세그먼트 서버용 쿠키까지 함께 담는다."""
        ordered = sorted(self._found.values(), key=lambda s: s.score, reverse=True)
        return tuple(
            replace(s, context=replace(s.context, cookies=cookies)) for s in ordered
        )


async def _open_page(page, page_url: str, config: Config) -> None:
    try:
        await page.goto(
            page_url,
            wait_until="domcontentloaded",
            timeout=int(config.timeout * 1000),
        )
    except Exception as exc:
        message = str(exc)
        raise DetectionError(
            f"페이지를 열지 못했습니다: {page_url}",
            hint=_describe_nav_error(message) or message.splitlines()[0],
        ) from exc


async def _wait_for_media(page, collector: _Collector, config: Config) -> None:
    """재생을 유도하고 매니페스트가 오갈 시간을 준다."""
    # 자동 재생되는 사이트를 위해 먼저 잠깐 기다린다
    await page.wait_for_timeout(1500)
    if not collector.has_any:
        await start_playback(page, lambda: collector.has_any)

    waited, step = 0.0, 0.5
    while waited < config.browser_wait:
        if collector.has_any and waited >= 2.0:
            break
        await page.wait_for_timeout(int(step * 1000))
        waited += step
    await collector.settle()


async def _read_tracks(page) -> tuple[SubtitleTrack, ...]:
    """모든 프레임의 <track> 자막을 모은다."""
    found: dict[str, SubtitleTrack] = {}
    for frame in page.frames:
        try:
            rows = await frame.evaluate(_TRACKS_SCRIPT)
        except Exception:
            continue  # 접근할 수 없는 프레임
        for row in rows:
            found.setdefault(
                row["url"],
                SubtitleTrack(
                    url=row["url"],
                    language=row["language"] or None,
                    name=row["name"] or None,
                    is_default=bool(row["def"]),
                ),
            )
    return tuple(found.values())


async def sniff_page(page_url: str, config: Config) -> SniffResult:
    """브라우저로 페이지를 열어 스트리밍 소스를 찾는다."""
    async with open_context(config) as context:
        page = await context.new_page()
        collector = _Collector(page)
        page.on("response", collector.on_response)

        await _open_page(page, page_url, config)
        await _wait_for_media(page, collector, config)

        title = (await page.title() or "").strip()
        cookies = from_playwright(await context.cookies())
        return SniffResult(
            sources=collector.results(cookies),
            title=title or None,
            final_url=page.url,
            subtitles=await _read_tracks(page),
            html=await page.content(),
            cookies=cookies,
        )
