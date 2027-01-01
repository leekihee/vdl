"""전체 흐름 조립.

  탐지 -> 매니페스트 분석 -> 화질 선택 -> 세그먼트 확정 -> 다운로드 -> 병합

CLI 든 GUI 든 inspect() 와 run_download() 만 부르면 된다.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .config import Config
from .detect.orchestrator import DetectionResult, detect
from .download.mux import MediaFiles, SubtitleFile, extract_audio, mux
from .download.segments import cleanup
from .download.subtitle_files import save_subtitles, select_subtitles
from .errors import ConfigError, VariantSelectionError
from .ffmpeg_setup import find_ffmpeg
from .manifest.loader import StreamInfo, probe
from .manifest.rank import promote_best_source
from .manifest.select import (
    VariantRow,
    describe_variants,
    is_audio_only,
    select_audio_track,
    select_variant,
)
from .models import AudioTrack, MediaKind, MediaSource, SubtitleTrack, Variant
from .naming import safe_filename, unique_path
from .progress import Reporter
from .transfer import Transfer, fetch_media, fetch_whole_file

AUDIO_FORMATS = (".m4a", ".mp3")
SUBTITLE_MODES = ("none", "file", "embed")
_KNOWN_SUFFIXES = frozenset(
    {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".flv", ".avi", ".ts", *AUDIO_FORMATS}
)


@dataclass(frozen=True, slots=True)
class DownloadRequest:
    """사용자가 요청한 내용."""

    url: str
    quality: str = "best"
    language: str | None = None
    output_name: str | None = None
    container: str = ".mp4"
    force_browser: bool = False
    skip_browser: bool = False
    source_index: int | None = None
    variant_index: int | None = None
    audio_format: str | None = None  # ".m4a" / ".mp3" 면 소리만 저장
    subtitles: str = "none"
    subtitle_languages: tuple[str, ...] = ()
    live_seconds: float | None = None  # None 이면 끝나거나 중지할 때까지

    def __post_init__(self) -> None:
        if self.audio_format is not None and self.audio_format not in AUDIO_FORMATS:
            raise ConfigError(f"지원하지 않는 오디오 형식입니다: {self.audio_format}")
        if self.subtitles not in SUBTITLE_MODES:
            raise ConfigError(f"지원하지 않는 자막 방식입니다: {self.subtitles}")
        if self.live_seconds is not None and self.live_seconds <= 0:
            raise ConfigError("녹화 시간은 0보다 커야 합니다.")


@dataclass(frozen=True, slots=True)
class Inspection:
    """탐지와 매니페스트 분석까지 끝난 상태."""

    detection: DetectionResult
    source: MediaSource
    info: StreamInfo
    rows: tuple[VariantRow, ...]


async def inspect(
    request: DownloadRequest,
    client: httpx.AsyncClient,
    config: Config,
    reporter: Reporter,
) -> Inspection:
    """페이지를 탐지하고 매니페스트를 읽어 화질 목록까지 만든다."""
    reporter.step(f"소스를 찾는 중: {request.url}")
    detection = await detect(
        request.url,
        client,
        config,
        force_browser=request.force_browser,
        skip_browser=request.skip_browser,
    )
    if request.source_index is None:
        sources = await promote_best_source(
            detection.sources, request.quality, client, config
        )
        detection = replace(detection, sources=sources)
    reporter.show_sources(detection)

    inspection = await inspect_source(
        detection, request.source_index, client, config, reporter
    )
    hls_count = sum(s.kind is MediaKind.HLS for s in detection.sources)
    if hls_count == 1 and len(inspection.info.variants) == 1:
        reporter.info(
            "이 소스에는 화질이 하나뿐입니다. 더 높은 화질이 필요하면 "
            "임베드나 개별 m3u8 대신 원래 영상 페이지 주소를 넣어보세요."
        )
    return inspection


async def inspect_source(
    detection: DetectionResult,
    source_index: int | None,
    client: httpx.AsyncClient,
    config: Config,
    reporter: Reporter,
) -> Inspection:
    """이미 탐지한 소스 중 하나의 매니페스트를 읽는다."""
    source = _pick_source(detection, source_index)
    reporter.step(f"매니페스트 분석 중: {source.kind.label}")
    info = await probe(source, client, config)

    return Inspection(
        detection=detection,
        source=source,
        info=info,
        rows=describe_variants(info.variants),
    )


def _pick_source(detection: DetectionResult, index: int | None) -> MediaSource:
    if index is None:
        return detection.best
    if not (1 <= index <= len(detection.sources)):
        raise VariantSelectionError(
            f"소스 번호 {index} 가 범위를 벗어났습니다 "
            f"(1 ~ {len(detection.sources)})."
        )
    return detection.sources[index - 1]


def _pick_variant(inspection: Inspection, request: DownloadRequest) -> Variant:
    if request.variant_index is not None:
        rows = inspection.rows
        if not (1 <= request.variant_index <= len(rows)):
            raise VariantSelectionError(
                f"화질 번호 {request.variant_index} 가 범위를 벗어났습니다 "
                f"(1 ~ {len(rows)})."
            )
        return rows[request.variant_index - 1].variant
    if not inspection.info.variants and inspection.info.audio_tracks:
        raise VariantSelectionError(
            "이 스트림에는 영상이 없고 소리만 있습니다.",
            hint="오디오만 저장(--audio m4a)으로 받아보세요.",
        )
    return select_variant(inspection.info.variants, request.quality)


def _pick_tracks(
    inspection: Inspection, request: DownloadRequest
) -> tuple[Variant | None, AudioTrack | None]:
    """받을 영상과 음성을 고른다. 오디오만 받을 때는 영상을 되도록 피한다."""
    info = inspection.info
    if request.audio_format:
        track = select_audio_track(info.audio_tracks, None, request.language)
        if track is not None:
            return None, track
        sound_only = [v for v in info.variants if is_audio_only(v)]
        if sound_only and request.variant_index is None:
            return max(sound_only, key=lambda v: v.bandwidth or 0), None

    variant = _pick_variant(inspection, request)
    return variant, select_audio_track(info.audio_tracks, variant, request.language)


def _output_path(
    inspection: Inspection, request: DownloadRequest, config: Config
) -> Path:
    """최종 저장 경로를 정한다."""
    source = inspection.source
    extension = request.container
    if request.audio_format:
        extension = request.audio_format
    elif source.kind is MediaKind.DIRECT:
        # 단일 파일은 원본 확장자를 살린다
        extension = Path(urlparse(source.url).path).suffix or request.container

    if request.output_name:
        given = Path(request.output_name)
        stem = given.stem if given.suffix.lower() in _KNOWN_SUFFIXES else given.name
        if given.suffix.lower() in _KNOWN_SUFFIXES and not request.audio_format:
            extension = given.suffix
        name = safe_filename(stem, source.url, extension)
    else:
        title = inspection.detection.title or source.title_hint
        name = safe_filename(title, source.url, extension)

    return unique_path(config.ensure_output_dir() / name)


async def run_download(
    request: DownloadRequest,
    inspection: Inspection,
    client: httpx.AsyncClient,
    config: Config,
    reporter: Reporter,
    stop: asyncio.Event | None = None,
) -> Path:
    """선택된 화질을 실제로 내려받아 최종 파일로 만든다.

    stop 을 설정하면 라이브 녹화를 멈추고 그때까지 받은 것을 저장한다.
    """
    variant, audio_track = _pick_tracks(inspection, request)
    output_path = _output_path(inspection, request, config)
    job = Transfer(
        client=client,
        config=config,
        reporter=reporter,
        context=inspection.source.context,
        output_path=output_path,
        stop=stop or asyncio.Event(),
        live_seconds=request.live_seconds,
    )
    reporter.step(_describe_choice(variant, audio_track))

    tracks = () if request.audio_format else _wanted_subtitles(inspection, request)
    if (
        inspection.source.kind is MediaKind.DIRECT
        and not request.audio_format
        and not (tracks and request.subtitles == "embed")
    ):
        # 가공할 것이 없으면 받은 그대로가 완성본이다
        url = variant.url if variant else inspection.source.url
        size = inspection.source.content_length or 0
        final = await fetch_whole_file(url, output_path.name, output_path, job, size)
        await _save_subtitles(tracks, final.parent, final.stem, job)
        return final

    ffmpeg = find_ffmpeg(config.ffmpeg_path)
    media = await fetch_media(inspection.info, variant, audio_track, job)
    final = await _finish(request, tracks, media, ffmpeg, job)

    if config.keep_temp:
        reporter.info(f"임시 폴더를 남겨둡니다: {media.work_dir}")
    else:
        cleanup(media.work_dir)
    return final


def _describe_choice(variant: Variant | None, audio_track: AudioTrack | None) -> str:
    parts = []
    if variant is not None:
        parts.append(f"화질 선택: {variant.resolution_label}")
    if audio_track is not None:
        parts.append(f"오디오: {audio_track.language or audio_track.name or '기본'}")
    return " / ".join(parts)


def _wanted_subtitles(
    inspection: Inspection, request: DownloadRequest
) -> tuple[SubtitleTrack, ...]:
    if request.subtitles == "none":
        return ()
    available = {
        t.url: t for t in (*inspection.info.subtitles, *inspection.detection.subtitles)
    }
    return select_subtitles(tuple(available.values()), request.subtitle_languages)


async def _save_subtitles(
    tracks: tuple[SubtitleTrack, ...], folder: Path, stem: str, job: Transfer
) -> tuple[SubtitleFile, ...]:
    if not tracks:
        return ()
    return await save_subtitles(
        tracks,
        folder,
        stem,
        client=job.client,
        config=job.config,
        context=job.context,
        reporter=job.reporter,
    )


async def _finish(
    request: DownloadRequest,
    tracks: tuple[SubtitleTrack, ...],
    media: MediaFiles,
    ffmpeg: str,
    job: Transfer,
) -> Path:
    """받아온 재료를 최종 파일로 만든다."""
    if media.is_live:
        # 라이브 자막은 녹화 시작 시점과 맞출 수 없다
        tracks = ()
    embedded: tuple[SubtitleFile, ...] = ()
    if request.subtitles == "embed":
        embedded = await _save_subtitles(tracks, media.work_dir, "subtitle", job)

    async with job.reporter.track_mux() as update:
        if request.audio_format:
            return await extract_audio(
                media, job.output_path, ffmpeg=ffmpeg, on_progress=update
            )
        final = await mux(
            media, job.output_path, ffmpeg=ffmpeg, subtitles=embedded, on_progress=update
        )

    if request.subtitles == "file":
        await _save_subtitles(tracks, final.parent, final.stem, job)
    return final
