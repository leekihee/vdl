"""하이브리드 탐지 제어.

순서는 비용이 싼 것부터다.

  0. 입력이 이미 미디어 주소면 그대로 쓴다 (0초)
  1. HTML 을 받아 정적 스캔 (약 1초)
  2. 걸리는 게 없으면 iframe 을 따라 들어가 다시 정적 스캔
  3. 그래도 없으면 브라우저를 띄워 네트워크를 엿듣는다 (5~15초)

정적 스캔으로 끝나는 사이트는 즉시 끝나고, JS 플레이어를 쓰는 사이트만
브라우저 비용을 낸다.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace

import httpx

from ..config import Config
from ..cookies import Cookie, load_cookie_file
from ..errors import DetectionError
from ..http_client import build_headers
from ..models import (
    DiscoveryMethod,
    MediaKind,
    MediaSource,
    RequestContext,
    SubtitleTrack,
)
from .browser_session import saved_cookies
from .browser_sniff import SniffResult, sniff_page
from .patterns import classify_content_type, classify_url, sniff_manifest
from .static_scan import ScanResult, scan_html

_MAX_IFRAME_DEPTH = 2
_MAX_IFRAMES_PER_PAGE = 3
_MAX_PAGE_BYTES = 20_000_000
_MAX_GUESSES = 5
_MAX_WRITTEN = 8


@dataclass(frozen=True, slots=True)
class DetectionResult:
    """탐지 최종 결과."""

    sources: tuple[MediaSource, ...]
    title: str | None
    page_url: str
    method: DiscoveryMethod
    subtitles: tuple[SubtitleTrack, ...] = ()

    @property
    def best(self) -> MediaSource:
        if not self.sources:
            raise DetectionError("탐지된 소스가 없습니다.")
        return self.sources[0]


def _as_direct_source(url: str, cookies: tuple[Cookie, ...]) -> MediaSource | None:
    """사용자가 매니페스트 주소를 바로 붙여넣은 경우를 처리한다."""
    kind = classify_url(url)
    if kind is None:
        return None
    return _media_source(url, kind, None, cookies)


def _media_source(
    url: str,
    kind: MediaKind,
    page_url: str | None,
    cookies: tuple[Cookie, ...],
) -> MediaSource:
    return MediaSource(
        url=url,
        kind=kind,
        context=RequestContext(page_url=page_url, cookies=cookies),
        found_by=DiscoveryMethod.STATIC,
    )


@dataclass(frozen=True, slots=True)
class _Page:
    """주소를 열어본 결과. HTML 이거나, 그 자체가 미디어다."""

    url: str
    html: str | None = None
    media: MediaKind | None = None


@dataclass(frozen=True, slots=True)
class _Sweep:
    """정적 스캔 결과."""

    sources: tuple[MediaSource, ...] = ()
    title: str | None = None
    subtitles: tuple[SubtitleTrack, ...] = ()


async def _fetch_page(
    client: httpx.AsyncClient,
    url: str,
    config: Config,
    cookies: tuple[Cookie, ...],
) -> _Page | None:
    """주소를 연다. 영상 파일이면 본문은 받지 않고 종류만 알려준다."""
    context = RequestContext(page_url=url, cookies=cookies)
    try:
        async with client.stream(
            "GET", url, headers=build_headers(config, context, url=url)
        ) as response:
            if response.status_code >= 400:
                return None
            final_url = str(response.url)
            content_type = response.headers.get("content-type") or ""
            kind = classify_content_type(content_type)
            if kind is not None:
                return _Page(final_url, media=kind)
            size = response.headers.get("content-length", "")
            if size.isdigit() and int(size) > _MAX_PAGE_BYTES:
                return None
            body = await _read_limited(response)
    except httpx.HTTPError:
        return None

    kind = sniff_manifest(body)
    if kind is not None:
        return _Page(final_url, media=kind)
    if "html" not in content_type.lower() and "xml" not in content_type.lower():
        return None
    encoding = response.charset_encoding or "utf-8"
    try:
        return _Page(final_url, html=body.decode(encoding, errors="replace"))
    except LookupError:
        return _Page(final_url, html=body.decode("utf-8", errors="replace"))


async def _read_limited(response: httpx.Response) -> bytes:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > _MAX_PAGE_BYTES:
            break
    return bytes(body)


async def _opens(
    client: httpx.AsyncClient, source: MediaSource, config: Config
) -> bool:
    """추측한 주소가 실제 미디어로 열리는지 앞부분만 받아 확인한다."""
    headers = build_headers(config, source.context, url=source.url)
    try:
        async with client.stream(
            "GET", source.url, headers={**headers, "range": "bytes=0-0"}
        ) as response:
            content_type = (response.headers.get("content-type") or "").lower()
            return response.status_code < 400 and "html" not in content_type
    except httpx.HTTPError:
        return False


async def _static_sweep(
    client: httpx.AsyncClient,
    page_url: str,
    config: Config,
    cookies: tuple[Cookie, ...],
) -> _Sweep:
    """정적 스캔을 iframe 까지 따라가며 수행한다. 찾으면 더 파고들지 않는다."""
    visited: set[str] = set()
    queue: list[tuple[str, int]] = [(page_url, 0)]
    title: str | None = None

    while queue:
        current, depth = queue.pop(0)
        if current in visited:
            continue
        visited.add(current)

        page = await _fetch_page(client, current, config, cookies)
        if page is None:
            continue
        if page.media is not None:
            found = _media_source(page.url, page.media, page_url, cookies)
            return _Sweep(sources=(found,), title=title)

        result = scan_html(page.html or "", page.url)
        title = title or result.title
        sources = await _confirmed(client, result, config, cookies)
        if sources:
            return _Sweep(sources, title, result.subtitles)

        if depth < _MAX_IFRAME_DEPTH:
            for frame_url in result.iframes[:_MAX_IFRAMES_PER_PAGE]:
                queue.append((frame_url, depth + 1))

    return _Sweep(title=title)


async def _confirmed(
    client: httpx.AsyncClient,
    result: ScanResult,
    config: Config,
    cookies: tuple[Cookie, ...],
) -> tuple[MediaSource, ...]:
    """추측한 주소는 열리는 것만 남긴다.

    헛것을 통과시키면 브라우저 탐지로 넘어갈 기회를 잃는다.
    """
    kept: list[MediaSource] = []
    guesses = 0
    for found in result.sources:
        source = replace(found, context=replace(found.context, cookies=cookies))
        if source.url in result.weak:
            guesses += 1
            if guesses > _MAX_GUESSES or not await _opens(client, source, config):
                continue
        kept.append(source)
    return tuple(kept)


async def detect(
    page_url: str,
    client: httpx.AsyncClient,
    config: Config,
    *,
    force_browser: bool = False,
    skip_browser: bool = False,
) -> DetectionResult:
    """페이지에서 스트리밍 소스를 찾는다.

    force_browser=True 면 정적 스캔을 건너뛰고 바로 브라우저를 쓴다.
    skip_browser=True 면 브라우저를 절대 쓰지 않는다.
    """
    cookies = load_cookie_file(config.cookies_file) if config.cookies_file else ()
    # 로그인 프로필은 브라우저만 쓸 수 있다. 정적으로 열면 비로그인 화면이 온다.
    force_browser = force_browser or config.use_profile

    if config.use_profile and classify_url(page_url) is not None:
        cookies = (*cookies, *await saved_cookies(config))
    direct = _as_direct_source(page_url, cookies)
    if direct is not None:
        return DetectionResult(
            sources=(direct,),
            title=None,
            page_url=page_url,
            method=DiscoveryMethod.STATIC,
        )

    title: str | None = None

    if not force_browser:
        sweep = await _static_sweep(client, page_url, config, cookies)
        title = sweep.title
        if sweep.sources:
            return DetectionResult(
                sources=sweep.sources,
                title=title,
                page_url=page_url,
                method=DiscoveryMethod.STATIC,
                subtitles=sweep.subtitles,
            )

    if skip_browser:
        raise DetectionError(
            f"정적 분석으로는 스트리밍 소스를 찾지 못했습니다: {page_url}",
            hint="--no-browser 를 빼고 다시 실행하면 브라우저로 탐지합니다.",
        )

    return await _detect_with_browser(page_url, client, config, title)


async def _written_manifests(
    client: httpx.AsyncClient, sniffed: SniffResult, config: Config
) -> tuple[MediaSource, ...]:
    """브라우저가 연 페이지에 적혀 있지만 아직 요청되지 않은 매니페스트.

    화질별 주소를 적어두고 재생 중인 것만 요청하는 플레이어가 많다.
    """
    result = scan_html(sniffed.html, sniffed.final_url)
    known = {s.url for s in sniffed.sources}
    written = [
        replace(s, context=replace(s.context, cookies=sniffed.cookies))
        for s in result.sources
        if s.kind is not MediaKind.DIRECT
        and s.url not in known
        and s.url not in result.weak
    ][:_MAX_WRITTEN]
    opened = await asyncio.gather(*(_opens(client, s, config) for s in written))
    return tuple(s for s, ok in zip(written, opened, strict=True) if ok)


async def _detect_with_browser(
    page_url: str, client: httpx.AsyncClient, config: Config, title: str | None
) -> DetectionResult:
    sniffed = await sniff_page(page_url, config)
    sources = (*sniffed.sources, *await _written_manifests(client, sniffed, config))
    if not sources:
        raise DetectionError(
            f"스트리밍 소스를 찾지 못했습니다: {page_url}",
            hint=(
                "로그인이 필요한 페이지라면 --login 으로 먼저 로그인하세요. "
                "재생 버튼을 눌러야 로드되는 구조라면 --headed 로 브라우저를 직접 보면서 "
                "--wait 값을 늘려보세요."
            ),
        )

    return DetectionResult(
        sources=tuple(sorted(sources, key=lambda s: s.score, reverse=True)),
        title=sniffed.title or title,
        page_url=sniffed.final_url,
        method=DiscoveryMethod.BROWSER,
        subtitles=sniffed.subtitles,
    )
