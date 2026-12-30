"""미디어 URL / MIME 타입 판별 규칙.

탐지기 전체가 "이 URL 이 다운로드 시작점인가"를 여기 한 곳에서 판단한다.
세그먼트 파일(.ts, video/mp2t)은 시작점이 아니므로 의도적으로 제외한다.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from ..models import MediaKind

# 단일 파일로 바로 받을 수 있는 컨테이너 확장자
_DIRECT_EXTENSIONS = (
    ".mp4",
    ".webm",
    ".m4v",
    ".mkv",
    ".flv",
    ".mov",
    ".avi",
    ".ogv",
)

_HLS_CONTENT_TYPES = frozenset(
    {
        "application/vnd.apple.mpegurl",
        "application/x-mpegurl",
        "application/mpegurl",
        "audio/mpegurl",
        "audio/x-mpegurl",
        "vnd.apple.mpegurl",
    }
)

_DASH_CONTENT_TYPES = frozenset(
    {"application/dash+xml", "video/vnd.mpeg.dash.mpd"}
)

# video/* 이지만 세그먼트 조각이라 시작점이 될 수 없는 것들
_SEGMENT_CONTENT_TYPES = frozenset(
    {"video/mp2t", "video/mp2ts", "video/iso.segment", "video/x-flv-segment"}
)

# 광고/추적으로 흔히 쓰이는 경로 조각
_NOISE_MARKERS = (
    "/ads/",
    "ads.",
    "/ad/",
    "advert",
    "doubleclick",
    "googlesyndication",
    "preroll",
    "midroll",
    "postroll",
    "/tracking/",
    "beacon",
    "analytics",
    "/pixel",
)

_MEDIA_URL_RE = re.compile(
    r"(?:https?:)?//[^\s\"'<>\\)\]}]+?"
    r"\.(?:m3u8|mpd|mp4|webm|m4v|mkv|flv|mov)\b"
    r"[^\s\"'<>\\)\]}]*",
    re.IGNORECASE,
)

_TRAILING_PUNCT = ".,;:!"


def classify_url(url: str) -> MediaKind | None:
    """URL 만 보고 미디어 종류를 판정한다. 미디어가 아니면 None."""
    if not url:
        return None

    path = urlparse(url).path.lower()
    if not path:
        return None

    # 확장자 뒤에 경로가 더 붙는 CDN 도 있어서 포함 여부로 본다
    if ".m3u8" in path:
        return MediaKind.HLS
    if ".mpd" in path:
        return MediaKind.DASH
    if path.endswith(_DIRECT_EXTENSIONS):
        return MediaKind.DIRECT
    return None


def classify_content_type(content_type: str | None) -> MediaKind | None:
    """Content-Type 헤더로 미디어 종류를 판정한다."""
    if not content_type:
        return None

    base = content_type.split(";", 1)[0].strip().lower()
    if not base:
        return None

    if base in _HLS_CONTENT_TYPES:
        return MediaKind.HLS
    if base in _DASH_CONTENT_TYPES:
        return MediaKind.DASH
    if base in _SEGMENT_CONTENT_TYPES:
        return None
    if base.startswith("video/"):
        return MediaKind.DIRECT
    return None


def find_media_urls(text: str) -> list[str]:
    """임의의 텍스트(HTML/JS/JSON)에서 미디어 URL 을 찾아낸다.

    JSON 안에 흔한 이스케이프(\\/)를 먼저 풀고 찾는다. 등장 순서를 지키며
    중복은 제거한다.
    """
    if not text:
        return []

    unescaped = text.replace("\\/", "/")
    found: list[str] = []
    seen: set[str] = set()

    for match in _MEDIA_URL_RE.finditer(unescaped):
        url = match.group(0).rstrip(_TRAILING_PUNCT)
        if url and url not in seen:
            seen.add(url)
            found.append(url)

    return found


def is_likely_noise(url: str) -> bool:
    """광고·추적용 미디어로 보이면 True."""
    lowered = url.lower()
    return any(marker in lowered for marker in _NOISE_MARKERS)
