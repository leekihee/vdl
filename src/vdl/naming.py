"""출력 파일명 만들기.

페이지 제목을 그대로 파일명으로 쓰면 윈도우에서 자주 깨진다.
금지 문자, 예약어, 끝의 점/공백을 모두 정리한다.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlparse

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE = re.compile(r"\s+")
_MAX_STEM = 120
_DEFAULT_STEM = "video"

# 윈도우가 장치 이름으로 예약해 둔 것들. 확장자가 붙어도 쓸 수 없다.
_RESERVED = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)


def _clean(raw: str) -> str:
    """금지 문자를 없애고 공백을 정리한다."""
    text = _INVALID_CHARS.sub("", raw)
    text = _WHITESPACE.sub(" ", text).strip()
    # 윈도우는 점이나 공백으로 끝나는 이름을 허용하지 않는다
    return text.rstrip(". ")


def _stem_from_url(url: str) -> str:
    """URL 경로의 마지막 조각을 파일명 후보로 쓴다."""
    path = urlparse(url).path
    basename = Path(unquote(path)).stem if path else ""
    return _clean(basename)


def safe_filename(
    title: str | None, fallback_url: str, extension: str = ".mp4"
) -> str:
    """제목에서 안전한 파일명을 만든다. 제목이 쓸모없으면 URL 에서 가져온다."""
    stem = _clean(title or "")
    if not stem:
        stem = _stem_from_url(fallback_url)
    if not stem:
        stem = _DEFAULT_STEM

    if len(stem) > _MAX_STEM:
        stem = stem[:_MAX_STEM].rstrip(". ")

    if stem.lower() in _RESERVED:
        stem = f"{stem}_"

    if not extension.startswith("."):
        extension = f".{extension}"

    return f"{stem}{extension}"


def unique_path(target: Path) -> Path:
    """이미 있는 파일을 덮어쓰지 않도록 '이름 (1).mp4' 형태로 비켜 간다."""
    if not target.exists():
        return target

    counter = 1
    while True:
        candidate = target.with_name(f"{target.stem} ({counter}){target.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1
