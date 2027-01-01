"""정적 HTML 스캐너.

브라우저를 띄우지 않고 HTML 본문만으로 미디어 소스를 찾는 빠른 경로다.
마트에서 진열대부터 훑는 단계에 해당한다 — 여기서 걸리면 1초 안에 끝난다.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..models import DiscoveryMethod, MediaSource, RequestContext, SubtitleTrack
from .patterns import (
    classify_url,
    find_media_urls,
    find_relative_media_urls,
    is_likely_noise,
)

# 미디어 주소가 자주 들어가는 meta 태그
_META_KEYS = (
    "og:video",
    "og:video:url",
    "og:video:secure_url",
    "twitter:player:stream",
    "video:url",
)

# 플레이어들이 즐겨 쓰는 data-* 속성
_DATA_ATTRS = (
    "data-src",
    "data-video",
    "data-video-src",
    "data-hls",
    "data-dash",
    "data-mp4",
    "data-url",
    "data-file",
    "data-stream",
)

_SKIP_IFRAME_PREFIXES = ("javascript:", "about:", "data:")


@dataclass(frozen=True, slots=True)
class ScanResult:
    """한 페이지를 훑은 결과."""

    sources: tuple[MediaSource, ...]
    iframes: tuple[str, ...]
    title: str | None
    # 스크립트 문자열에서 추측한 주소들. 실제로 열리는지 확인이 필요하다.
    weak: frozenset[str] = frozenset()
    subtitles: tuple[SubtitleTrack, ...] = ()


def _extract_subtitles(
    soup: BeautifulSoup, page_url: str
) -> tuple[SubtitleTrack, ...]:
    """<track> 태그의 자막을 모은다."""
    found: dict[str, SubtitleTrack] = {}
    for tag in soup.find_all("track"):
        src = (tag.get("src") or "").strip()
        kind = (tag.get("kind") or "subtitles").lower()
        if not src or kind not in {"subtitles", "captions"}:
            continue
        url = urljoin(page_url, src)
        found.setdefault(
            url,
            SubtitleTrack(
                url=url,
                language=tag.get("srclang") or None,
                name=tag.get("label") or None,
                is_default=tag.has_attr("default"),
            ),
        )
    return tuple(found.values())


def _extract_title(soup: BeautifulSoup) -> str | None:
    og_title = soup.find("meta", attrs={"property": "og:title"})
    if og_title and og_title.get("content", "").strip():
        return og_title["content"].strip()

    if soup.title and soup.title.string:
        text = soup.title.string.strip()
        if text:
            return text
    return None


def _candidate_urls(soup: BeautifulSoup, html: str) -> list[str]:
    """HTML 에서 미디어 후보 주소를 등장 순서대로 모은다."""
    raw: list[str] = []

    for key in _META_KEYS:
        for meta in soup.find_all("meta", attrs={"property": key}):
            raw.append(meta.get("content", ""))
        for meta in soup.find_all("meta", attrs={"name": key}):
            raw.append(meta.get("content", ""))

    for tag_name in ("video", "source", "audio", "embed"):
        for tag in soup.find_all(tag_name):
            raw.append(tag.get("src", ""))

    for link in soup.find_all("link", attrs={"as": "video"}):
        raw.append(link.get("href", ""))

    for attr in _DATA_ATTRS:
        for tag in soup.find_all(attrs={attr: True}):
            raw.append(tag.get(attr, ""))

    # 인라인 스크립트/JSON 안에 숨은 절대 주소까지 훑는다
    raw.extend(find_media_urls(html))

    return [value.strip() for value in raw if value and value.strip()]


def _extract_iframes(soup: BeautifulSoup, page_url: str) -> tuple[str, ...]:
    """따라 들어갈 만한 iframe 주소를 모은다. 광고 프레임은 제외."""
    found: list[str] = []
    seen: set[str] = set()

    for frame in soup.find_all("iframe"):
        src = (frame.get("src") or "").strip()
        if not src or src.lower().startswith(_SKIP_IFRAME_PREFIXES):
            continue
        absolute = urljoin(page_url, src)
        if is_likely_noise(absolute) or absolute in seen:
            continue
        seen.add(absolute)
        found.append(absolute)

    return tuple(found)


def scan_html(html: str, page_url: str) -> ScanResult:
    """HTML 본문에서 미디어 소스와 따라갈 iframe 을 뽑는다."""
    if not html or not html.strip():
        return ScanResult(sources=(), iframes=(), title=None)

    soup = BeautifulSoup(html, "lxml")
    title = _extract_title(soup)
    context = RequestContext(headers={}, page_url=page_url)

    sources: list[MediaSource] = []
    seen: set[str] = set()

    firm = _candidate_urls(soup, html)
    guesses = find_relative_media_urls(html)
    firm_urls = {urljoin(page_url, value) for value in firm}

    for candidate in (*firm, *guesses):
        absolute = urljoin(page_url, candidate)
        if absolute in seen or is_likely_noise(absolute):
            continue

        kind = classify_url(absolute)
        if kind is None:
            continue

        seen.add(absolute)
        sources.append(
            MediaSource(
                url=absolute,
                kind=kind,
                context=context,
                found_by=DiscoveryMethod.STATIC,
                title_hint=title,
            )
        )

    # 점수가 높은 순(HLS > DASH > 직접 파일). 같은 점수는 등장 순서 유지.
    sources.sort(key=lambda s: s.score, reverse=True)

    return ScanResult(
        sources=tuple(sources),
        iframes=_extract_iframes(soup, page_url),
        title=title,
        weak=frozenset(s.url for s in sources if s.url not in firm_urls),
        subtitles=_extract_subtitles(soup, page_url),
    )
