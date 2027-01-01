"""매니페스트 적재기.

HLS / DASH / 직접 파일이라는 서로 다른 세 가지를 하나의 인터페이스로 묶는다.

  probe()            -> 화질 목록 등 "보여줄 정보"
  resolve_segments() -> 선택된 화질의 "받을 목록"

HLS 는 마스터 -> 미디어 플레이리스트로 두 번 받아야 하고, DASH 는 MPD 한 번이면
끝나며, 직접 파일은 매니페스트 자체가 없다. 그 차이를 여기서 흡수한다.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from ..config import Config
from ..errors import ManifestError, VariantSelectionError
from ..http_client import build_headers, request_text
from ..models import (
    AudioTrack,
    MediaKind,
    MediaSource,
    Segment,
    SubtitleTrack,
    Variant,
)
from .dash import DashParseResult, parse_mpd
from .hls import (
    MediaPlaylistResult,
    is_master_playlist,
    parse_master,
    parse_media_playlist,
    parse_subtitles,
)


@dataclass(frozen=True, slots=True)
class StreamInfo:
    """사용자에게 보여주고 화질을 고르게 할 정보."""

    source: MediaSource
    variants: tuple[Variant, ...]
    audio_tracks: tuple[AudioTrack, ...] = ()
    duration: float | None = None
    is_live: bool = False
    dash: DashParseResult | None = None
    hls_segments: tuple[Segment, ...] | None = None
    subtitles: tuple[SubtitleTrack, ...] = ()


@dataclass(frozen=True, slots=True)
class ResolvedSegments:
    """다운로드 직전의 최종 세그먼트 목록."""

    video: tuple[Segment, ...]
    audio: tuple[Segment, ...] = ()
    duration: float | None = None
    is_live: bool = False


async def probe(
    source: MediaSource, client: httpx.AsyncClient, config: Config
) -> StreamInfo:
    """소스 종류에 맞춰 매니페스트를 읽고 화질 목록을 만든다."""
    if source.kind is MediaKind.HLS:
        return await _probe_hls(source, client, config)
    if source.kind is MediaKind.DASH:
        return await _probe_dash(source, client, config)
    return await _probe_direct(source, client, config)


async def _probe_hls(
    source: MediaSource, client: httpx.AsyncClient, config: Config
) -> StreamInfo:
    content = await request_text(
        client, source.url, config=config, context=source.context
    )

    if is_master_playlist(content):
        variants, audio_tracks = parse_master(content, source.url)
        return StreamInfo(
            source=source,
            variants=variants,
            audio_tracks=audio_tracks,
            subtitles=parse_subtitles(content, source.url),
        )

    # 마스터 없이 미디어 플레이리스트가 바로 온 경우 — 화질 선택지가 하나다
    result = parse_media_playlist(content, source.url)
    return StreamInfo(
        source=source,
        variants=(Variant(url=source.url, mime_type="application/x-mpegurl"),),
        duration=result.duration,
        is_live=result.is_live,
        hls_segments=result.segments,
    )


async def _probe_dash(
    source: MediaSource, client: httpx.AsyncClient, config: Config
) -> StreamInfo:
    content = await request_text(
        client, source.url, config=config, context=source.context
    )
    parsed = parse_mpd(content, source.url)

    variants = tuple(s.variant for s in parsed.video if s.variant is not None)
    audio_tracks = tuple(s.audio for s in parsed.audio if s.audio is not None)
    if not variants and not audio_tracks:
        raise ManifestError("MPD 에 재생 가능한 스트림이 없습니다.")

    return StreamInfo(
        source=source,
        variants=variants,
        audio_tracks=audio_tracks,
        duration=parsed.duration,
        is_live=parsed.is_live,
        dash=parsed,
        subtitles=parsed.subtitles,
    )


async def _probe_direct(
    source: MediaSource, client: httpx.AsyncClient, config: Config
) -> StreamInfo:
    """단일 파일은 매니페스트가 없다. 크기만 확인해 한 줄짜리 목록을 만든다."""
    size = source.content_length
    mime = source.content_type

    if size is None:
        try:
            response = await client.head(
                source.url,
                headers=build_headers(config, source.context, url=source.url),
            )
            if response.status_code < 400:
                raw = response.headers.get("content-length")
                size = int(raw) if raw and raw.isdigit() else None
                mime = mime or response.headers.get("content-type")
        except httpx.HTTPError:
            pass  # HEAD 를 막는 서버도 있다. 크기를 모르는 채로 진행한다.

    return StreamInfo(
        source=source,
        variants=(Variant(url=source.url, mime_type=mime),),
        duration=None,
    )


async def resolve_segments(
    info: StreamInfo,
    variant: Variant | None,
    audio_track: AudioTrack | None,
    client: httpx.AsyncClient,
    config: Config,
) -> ResolvedSegments:
    """선택된 화질/오디오에 대응하는 세그먼트 목록을 확정한다.

    variant 가 None 이면 오디오만 받는다. 직접 파일은 여기로 오지 않는다.
    """
    if info.source.kind is MediaKind.DASH:
        return _resolve_dash(info, variant, audio_track)

    return await _resolve_hls(info, variant, audio_track, client, config)


def _resolve_dash(
    info: StreamInfo, variant: Variant | None, audio_track: AudioTrack | None
) -> ResolvedSegments:
    if info.dash is None:
        raise ManifestError("DASH 파싱 결과가 없습니다.")

    video: tuple[Segment, ...] = ()
    if variant is not None:
        video_stream = next(
            (s for s in info.dash.video if s.variant and s.variant.url == variant.url),
            None,
        )
        if video_stream is None:
            raise VariantSelectionError("선택한 화질에 해당하는 DASH 스트림이 없습니다.")
        video = video_stream.segments

    audio: tuple[Segment, ...] = ()
    if audio_track is not None:
        audio_stream = next(
            (s for s in info.dash.audio if s.audio and s.audio.url == audio_track.url),
            None,
        )
        if audio_stream is not None:
            audio = audio_stream.segments

    return ResolvedSegments(video=video, audio=audio, duration=info.dash.duration)


async def _resolve_hls(
    info: StreamInfo,
    variant: Variant | None,
    audio_track: AudioTrack | None,
    client: httpx.AsyncClient,
    config: Config,
) -> ResolvedSegments:
    async def _load(url: str) -> MediaPlaylistResult:
        content = await request_text(
            client, url, config=config, context=info.source.context
        )
        return parse_media_playlist(content, url)

    video: tuple[Segment, ...] = ()
    audio: tuple[Segment, ...] = ()
    duration, is_live = info.duration, info.is_live

    if variant is not None:
        if info.hls_segments is not None and variant.url == info.source.url:
            video = info.hls_segments
        else:
            result = await _load(variant.url)
            video, duration = result.segments, result.duration
            is_live = result.is_live

    if audio_track is not None:
        result = await _load(audio_track.url)
        audio = result.segments
        duration = duration or result.duration
        is_live = is_live or result.is_live

    return ResolvedSegments(video, audio, duration, is_live)
