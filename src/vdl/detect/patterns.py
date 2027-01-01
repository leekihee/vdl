"""미디어 URL / MIME 타입 판별 규칙.

탐지기 전체가 "이 URL 이 다운로드 시작점인가"를 여기 한 곳에서 판단한다.
세그먼트 파일(.ts, video/mp2t)은 시작점이 아니므로 의도적으로 제외한다.
"""

from __future__ import annotations

import re
from urllib.parse import unquote, urlparse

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

# 호스트의 한 마디가 ads 로 끝날 때만 광고로 본다. 단순 포함 검사는
# uploads.example.com 이나 downloads.example.com 까지 걸러낸다.
_AD_HOST_RE = re.compile(r"(?:^|[.-])ads\d*\.", re.IGNORECASE)

# 따옴표 안의 상대 주소. 파일 이름만 있거나 템플릿 변수가 섞이면 제외한다.
_RELATIVE_RE = re.compile(
    r"[\"'](\.{0,2}/(?!/)[^\s\"'<>\\${}]*?\w\.(?:m3u8|mpd|mp4|webm|m4v)"
    r"(?:\?[^\s\"'<>\\${}]*)?)[\"']",
    re.IGNORECASE,
)

# 다른 주소의 파라미터로 들어간 퍼센트 인코딩 주소
_QUOTED_URL_RE = re.compile(r"https?%3A%2F%2F[^\s\"'<>&]+", re.IGNORECASE)

_ESCAPES = (
    ("\\/", "/"),
    ("\\u002F", "/"),
    ("\\u002f", "/"),
    ("\\x2F", "/"),
    ("\\x2f", "/"),
    ("\\u0026", "&"),
    # html.unescape 는 세미콜론 없는 '&region=' 까지 '®ion=' 으로 바꾸므로 쓰지 않는다
    ("&amp;", "&"),
    ("&quot;", '"'),
    ("&#47;", "/"),
    ("&#x2F;", "/"),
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

    JS/HTML/퍼센트 인코딩을 먼저 풀고 찾는다. 등장 순서를 지키며 중복은
    제거한다.
    """
    if not text:
        return []

    # 퍼센트 인코딩된 것을 먼저 떼어낸다. 남겨두면 바깥 주소와 섞인다.
    plain = decode_text(text)
    nested = "\n".join(unquote(m) for m in _QUOTED_URL_RE.findall(plain))
    unescaped = f"{_QUOTED_URL_RE.sub(' ', plain)}\n{nested}"
    found: list[str] = []
    seen: set[str] = set()

    for match in _MEDIA_URL_RE.finditer(unescaped):
        url = match.group(0).rstrip(_TRAILING_PUNCT)
        if url and url not in seen:
            seen.add(url)
            found.append(url)

    return found


def decode_text(text: str) -> str:
    """JS 이스케이프와 HTML 엔티티를 푼다."""
    for escaped, plain in _ESCAPES:
        text = text.replace(escaped, plain)
    return text


def find_relative_media_urls(text: str) -> list[str]:
    """스크립트 문자열에 든 상대 미디어 경로를 찾는다.

    절대 주소보다 오탐이 많으므로 호출하는 쪽에서 실제로 열리는지
    확인해야 한다.
    """
    return list(dict.fromkeys(_RELATIVE_RE.findall(decode_text(text or ""))))


def sniff_manifest(body: bytes) -> MediaKind | None:
    """본문 앞부분만 보고 매니페스트인지 판정한다. 확장자가 없을 때 쓴다."""
    head = body[:1024].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"#EXTM3U"):
        return MediaKind.HLS
    if head.startswith(b"<") and b"<MPD" in head:
        return MediaKind.DASH
    return None


def is_likely_noise(url: str) -> bool:
    """광고·추적용 미디어로 보이면 True."""
    lowered = url.lower()
    if _AD_HOST_RE.search(urlparse(lowered).hostname or ""):
        return True
    return any(marker in lowered for marker in _NOISE_MARKERS)
