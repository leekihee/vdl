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

from dataclasses import dataclass

import httpx

from ..config import Config
from ..errors import BrowserUnavailableError, DetectionError
from ..http_client import build_headers
from ..models import DiscoveryMethod, MediaSource, RequestContext
from .browser_sniff import sniff_page
from .patterns import classify_url
from .static_scan import scan_html

_MAX_IFRAME_DEPTH = 2
_MAX_IFRAMES_PER_PAGE = 3


@dataclass(frozen=True, slots=True)
class DetectionResult:
    """탐지 최종 결과."""

    sources: tuple[MediaSource, ...]
    title: str | None
    page_url: str
    method: DiscoveryMethod

    @property
    def best(self) -> MediaSource:
        if not self.sources:
            raise DetectionError("탐지된 소스가 없습니다.")
        return self.sources[0]


def _as_direct_source(url: str) -> MediaSource | None:
    """사용자가 매니페스트 주소를 바로 붙여넣은 경우를 처리한다."""
    kind = classify_url(url)
    if kind is None:
        return None
    return MediaSource(
        url=url,
        kind=kind,
        context=RequestContext(headers={}, page_url=None),
        found_by=DiscoveryMethod.STATIC,
    )


async def _fetch_html(
    client: httpx.AsyncClient, url: str, config: Config
) -> tuple[str, str] | None:
    """HTML 을 받아 (본문, 최종 URL) 을 돌려준다. HTML 이 아니면 None."""
    try:
        response = await client.get(
            url,
            headers=build_headers(config, RequestContext(headers={}, page_url=url)),
        )
    except httpx.HTTPError:
        return None

    if response.status_code >= 400:
        return None

    content_type = (response.headers.get("content-type") or "").lower()
    if "html" not in content_type and "xml" not in content_type:
        return None

    return response.text, str(response.url)


async def _static_sweep(
    client: httpx.AsyncClient, page_url: str, config: Config
) -> tuple[tuple[MediaSource, ...], str | None]:
    """정적 스캔을 iframe 까지 따라가며 수행한다."""
    visited: set[str] = set()
    queue: list[tuple[str, int]] = [(page_url, 0)]
    collected: list[MediaSource] = []
    title: str | None = None

    while queue:
        current, depth = queue.pop(0)
        if current in visited:
            continue
        visited.add(current)

        fetched = await _fetch_html(client, current, config)
        if fetched is None:
            continue

        html, final_url = fetched
        result = scan_html(html, final_url)

        if title is None:
            title = result.title
        collected.extend(result.sources)

        if collected:
            break  # 찾았으면 더 파고들지 않는다

        if depth < _MAX_IFRAME_DEPTH:
            for frame_url in result.iframes[:_MAX_IFRAMES_PER_PAGE]:
                queue.append((frame_url, depth + 1))

    unique: dict[str, MediaSource] = {}
    for source in collected:
        unique.setdefault(source.url, source)

    ordered = sorted(unique.values(), key=lambda s: s.score, reverse=True)
    return tuple(ordered), title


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
    direct = _as_direct_source(page_url)
    if direct is not None:
        return DetectionResult(
            sources=(direct,),
            title=None,
            page_url=page_url,
            method=DiscoveryMethod.STATIC,
        )

    title: str | None = None

    if not force_browser:
        sources, title = await _static_sweep(client, page_url, config)
        if sources:
            return DetectionResult(
                sources=sources,
                title=title,
                page_url=page_url,
                method=DiscoveryMethod.STATIC,
            )

    if skip_browser:
        raise DetectionError(
            f"정적 분석으로는 스트리밍 소스를 찾지 못했습니다: {page_url}",
            hint="--no-browser 를 빼고 다시 실행하면 브라우저로 탐지합니다.",
        )

    try:
        sniffed = await sniff_page(page_url, config)
    except BrowserUnavailableError:
        raise
    except DetectionError:
        raise

    if not sniffed.sources:
        raise DetectionError(
            f"스트리밍 소스를 찾지 못했습니다: {page_url}",
            hint=(
                "로그인이 필요한 페이지이거나, 재생 버튼을 눌러야 로드되는 "
                "구조일 수 있습니다. --headed 로 브라우저를 직접 보면서 "
                "--wait 값을 늘려보세요."
            ),
        )

    return DetectionResult(
        sources=sniffed.sources,
        title=sniffed.title or title,
        page_url=sniffed.final_url,
        method=DiscoveryMethod.BROWSER,
    )
