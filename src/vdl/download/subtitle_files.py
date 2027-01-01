"""자막 트랙을 받아 SRT 파일로 저장한다."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Sequence

import httpx

from ..config import Config
from ..errors import ManifestError, VdlError
from ..http_client import request_bytes, request_text
from ..manifest.hls import parse_media_playlist
from ..models import RequestContext, Segment, SubtitleTrack
from ..progress import Reporter
from ..subtitles import decode_document, to_srt
from .decrypt import KeyCache
from .mux import SubtitleFile

_UNSAFE_RE = re.compile(r"[^\w-]+")


def select_subtitles(
    tracks: Sequence[SubtitleTrack], languages: Sequence[str] = ()
) -> tuple[SubtitleTrack, ...]:
    """요청한 언어의 자막만 고른다. 지정하지 않으면 전부. 'ko' 는 'ko-KR' 도 맞다."""
    if not languages:
        return tuple(tracks)
    wanted = [language.strip().lower() for language in languages if language.strip()]
    return tuple(
        track
        for track in tracks
        if any(
            (track.language or "").lower() == want
            or (track.language or "").lower().startswith(f"{want}-")
            for want in wanted
        )
    )


async def _segments_of(
    track: SubtitleTrack,
    client: httpx.AsyncClient,
    config: Config,
    context: RequestContext,
) -> tuple[Segment, ...]:
    if track.segments:
        return track.segments
    if not track.is_playlist:
        return (Segment(index=0, url=track.url),)
    content = await request_text(client, track.url, config=config, context=context)
    return parse_media_playlist(content, track.url).segments


async def _read_track(
    track: SubtitleTrack,
    client: httpx.AsyncClient,
    config: Config,
    context: RequestContext,
) -> str:
    segments = await _segments_of(track, client, config, context)
    keys = KeyCache(client, config)
    gate = asyncio.Semaphore(config.concurrency)

    async def _fetch(segment: Segment) -> bytes:
        async with gate:
            raw = await request_bytes(
                client,
                segment.url,
                config=config,
                context=context,
                byte_range=segment.byte_range,
            )
        return await keys.decrypt(segment, raw, context)

    bodies = await asyncio.gather(*(_fetch(s) for s in segments))
    cues = decode_document(bodies)
    if not cues:
        raise ManifestError("자막 내용이 비어 있습니다.")
    return to_srt(cues)


async def save_subtitles(
    tracks: Sequence[SubtitleTrack],
    folder: Path,
    stem: str,
    *,
    client: httpx.AsyncClient,
    config: Config,
    context: RequestContext,
    reporter: Reporter,
) -> tuple[SubtitleFile, ...]:
    """자막을 '이름.언어.srt' 로 저장한다. 실패한 자막은 알리고 넘어간다."""
    folder.mkdir(parents=True, exist_ok=True)
    saved: list[SubtitleFile] = []
    for track in tracks:
        try:
            text = await _read_track(track, client, config, context)
        except VdlError as exc:
            # 자막 하나 때문에 영상까지 못 받게 하지 않는다
            reporter.warn(f"자막을 받지 못했습니다 ({track.label}): {exc}")
            continue
        path = _free_name(folder, stem, _UNSAFE_RE.sub("_", track.label))
        path.write_text(text, encoding="utf-8")
        saved.append(SubtitleFile(path, track.language))
        reporter.info(f"자막 저장: {path.name}")
    return tuple(saved)


def _free_name(folder: Path, stem: str, label: str) -> Path:
    candidate = folder / f"{stem}.{label}.srt"
    number = 2
    while candidate.exists():
        candidate = folder / f"{stem}.{label}-{number}.srt"
        number += 1
    return candidate
