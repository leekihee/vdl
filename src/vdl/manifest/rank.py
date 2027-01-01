"""여러 HLS 소스 중 요청한 화질이 들어 있는 것을 고른다.

화질마다 m3u8 이 따로 있는 페이지가 많고, 마스터보다 저화질 재생목록이 먼저
잡히기도 한다. 발견한 순서만 믿으면 낮은 화질을 받게 되므로 내용을 읽어 비교한다.
맨 앞 소스와 같은 영상인 것만 비교해서 광고나 추천 영상으로 바뀌지 않게 한다.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from typing import Sequence
from urllib.parse import urlsplit

import httpx

from ..config import Config
from ..errors import VdlError
from ..http_client import build_headers
from ..models import MediaKind, MediaSource, Segment, Variant
from .loader import probe, resolve_segments
from .select import is_audio_only, select_variant

_MAX_CANDIDATES = 8
_PROBE_TIMEOUT = 15.0
_SAME_LENGTH_SLACK = 2.0  # 화질마다 마지막 조각 길이가 조금씩 다르다


@dataclass(frozen=True, slots=True)
class _Candidate:
    """내용을 읽어본 소스 하나."""

    source: MediaSource
    variants: tuple[Variant, ...]
    segments: tuple[Segment, ...]
    duration: float | None
    is_live: bool

    def lists(self, other: _Candidate) -> bool:
        """이 마스터의 화질 목록에 other 가 들어 있는가. 토큰은 무시한다."""
        path = urlsplit(other.source.url).path
        return any(
            v.url != self.source.url and urlsplit(v.url).path == path
            for v in self.variants
        )

    def same_video(self, other: _Candidate) -> bool:
        if self.lists(other) or other.lists(self):
            return True
        if self.is_live or other.is_live or not self.duration or not other.duration:
            return False
        return abs(self.duration - other.duration) <= _SAME_LENGTH_SLACK


async def promote_best_source(
    sources: Sequence[MediaSource],
    quality: str,
    client: httpx.AsyncClient,
    config: Config,
) -> tuple[MediaSource, ...]:
    """요청한 화질의 소스를 맨 앞으로 옮긴 목록. 비교할 것이 없으면 그대로."""
    ordered = tuple(sources)
    hls = [s for s in ordered if s.kind is MediaKind.HLS][:_MAX_CANDIDATES]
    if len(hls) < 2 or hls[0] is not ordered[0]:
        return ordered

    quick = replace(config, retries=min(config.retries, 1))
    first, *others = await asyncio.gather(*(_read(s, client, quick) for s in hls))
    if first is None:
        return ordered
    group = [first, *(c for c in others if c is not None and first.same_video(c))]
    group = [c for c in group if not any(m.lists(c) for m in group)]
    if len(group) < 2 and group[0] is first:
        return ordered

    best = (await _pick(group, quality, client, quick)).source
    return (best, *(s for s in ordered if s is not best))


async def _read(
    source: MediaSource, client: httpx.AsyncClient, config: Config
) -> _Candidate | None:
    """소스의 화질 목록과 길이를 읽는다. 열리지 않으면 None."""

    async def _load() -> _Candidate:
        info = await probe(source, client, config)
        top = select_variant(info.variants)
        media = await resolve_segments(info, top, None, client, config)
        return _Candidate(
            source, info.variants, media.video, media.duration, media.is_live
        )

    try:
        return await asyncio.wait_for(_load(), _PROBE_TIMEOUT)
    except (VdlError, httpx.HTTPError, asyncio.TimeoutError):
        return None


async def _pick(
    group: Sequence[_Candidate], quality: str, client: httpx.AsyncClient, config: Config
) -> _Candidate:
    """모든 소스의 화질을 한데 모아 고른 뒤, 그 화질을 가진 소스를 돌려준다."""
    offers = [(v, c) for c in group for v in c.variants if not is_audio_only(v)]
    known = [(v, c) for v, c in offers if v.height]
    if not known:
        rates = await asyncio.gather(*(_bitrate(c, client, config) for c in group))
        known = [
            (replace(c.variants[0], bandwidth=rate), c)
            for c, rate in zip(group, rates, strict=True)
        ]
    picked = select_variant([v for v, _ in known], quality)
    return next(c for v, c in known if v is picked)


async def _bitrate(
    candidate: _Candidate, client: httpx.AsyncClient, config: Config
) -> int | None:
    """가운데 조각의 크기로 비트레이트를 어림한다. 본문은 받지 않는다."""
    media = [s for s in candidate.segments if not s.is_init and s.duration > 0]
    if not media:
        return None
    segment = media[len(media) // 2]
    if segment.byte_range:
        return int(segment.byte_range[1] * 8 / segment.duration)

    headers = build_headers(config, candidate.source.context, url=segment.url)
    try:
        async with client.stream(
            "GET", segment.url, headers={**headers, "range": "bytes=0-0"}
        ) as response:
            if response.status_code >= 400:
                return None
            size = response.headers.get("content-range", "").rpartition("/")[2]
            if response.status_code != 206:
                size = response.headers.get("content-length", "")
    except httpx.HTTPError:
        return None
    return int(int(size) * 8 / segment.duration) if size.isdigit() else None
