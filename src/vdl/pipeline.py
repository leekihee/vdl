"""전체 흐름 조립.

  탐지 -> 매니페스트 분석 -> 화질 선택 -> 세그먼트 확정 -> 다운로드 -> 병합

CLI 든 GUI 든 이 두 함수만 부르면 된다.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .config import Config
from .detect.orchestrator import DetectionResult, detect
from .download.direct import download_direct
from .download.mux import mux
from .download.segments import cleanup, download_segments, work_dir_for
from .errors import VariantSelectionError
from .ffmpeg_setup import find_ffmpeg
from .manifest.loader import StreamInfo, probe, resolve_segments
from .manifest.select import VariantRow, describe_variants, select_audio_track, select_variant
from .models import AudioTrack, MediaKind, MediaSource, Variant
from .naming import safe_filename, unique_path
from .progress import Reporter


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
    reporter.show_sources(detection)

    source = _pick_source(detection, request.source_index)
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
    return select_variant(inspection.info.variants, request.quality)


def _output_path(
    inspection: Inspection, request: DownloadRequest, config: Config
) -> Path:
    """최종 저장 경로를 정한다."""
    if request.output_name:
        stem = Path(request.output_name).stem
        suffix = Path(request.output_name).suffix or request.container
        name = safe_filename(stem, inspection.source.url, suffix)
    else:
        extension = request.container
        if inspection.source.kind is MediaKind.DIRECT:
            # 단일 파일은 원본 확장자를 살린다
            url_suffix = Path(urlparse(inspection.source.url).path).suffix
            extension = url_suffix or request.container
        title = inspection.detection.title or inspection.source.title_hint
        name = safe_filename(title, inspection.source.url, extension)

    return unique_path(config.ensure_output_dir() / name)


async def run_download(
    request: DownloadRequest,
    inspection: Inspection,
    client: httpx.AsyncClient,
    config: Config,
    reporter: Reporter,
) -> Path:
    """선택된 화질을 실제로 내려받아 최종 파일로 만든다."""
    variant = _pick_variant(inspection, request)
    audio_track = select_audio_track(
        inspection.info.audio_tracks, variant, request.language
    )
    output_path = _output_path(inspection, request, config)

    reporter.step(
        f"화질 선택: {variant.resolution_label}"
        + (f" / 오디오: {audio_track.language or audio_track.name}" if audio_track else "")
    )

    if inspection.source.kind is MediaKind.DIRECT and audio_track is None:
        return await _download_single_file(
            inspection, variant, output_path, client, config, reporter
        )

    return await _download_and_mux(
        inspection, variant, audio_track, output_path, client, config, reporter
    )


async def _download_single_file(
    inspection: Inspection,
    variant: Variant,
    output_path: Path,
    client: httpx.AsyncClient,
    config: Config,
    reporter: Reporter,
) -> Path:
    """단일 파일은 그대로 받으면 끝이다. 병합이 필요 없다."""
    total = inspection.source.content_length or 0
    async with reporter.track_direct(output_path.name, total) as update:
        await download_direct(
            variant.url,
            client=client,
            config=config,
            output_path=output_path,
            context=inspection.source.context,
            on_progress=update,
        )
    return output_path


async def _download_and_mux(
    inspection: Inspection,
    variant: Variant,
    audio_track: AudioTrack | None,
    output_path: Path,
    client: httpx.AsyncClient,
    config: Config,
    reporter: Reporter,
) -> Path:
    """세그먼트를 받아 ffmpeg 으로 합친다."""
    ffmpeg = find_ffmpeg(config.ffmpeg_path)

    resolved = await resolve_segments(
        inspection.info, variant, audio_track, client, config
    )

    video_dir = work_dir_for(resolved.video, output_path)
    async with reporter.track_segments("영상", len(resolved.video)) as update:
        video_file = await download_segments(
            resolved.video,
            client=client,
            config=config,
            work_dir=video_dir,
            context=inspection.source.context,
            on_progress=update,
        )

    audio_file = None
    audio_dir = None
    if resolved.audio:
        audio_dir = work_dir_for(resolved.audio, output_path)
        async with reporter.track_segments("오디오", len(resolved.audio)) as update:
            audio_file = await download_segments(
                resolved.audio,
                client=client,
                config=config,
                work_dir=audio_dir,
                context=inspection.source.context,
                on_progress=update,
            )

    async with reporter.track_mux() as update:
        await mux(
            ffmpeg=ffmpeg,
            video_path=video_file,
            audio_path=audio_file,
            output_path=output_path,
            total_duration=resolved.duration or inspection.info.duration,
            on_progress=update,
        )

    if not config.keep_temp:
        cleanup(video_dir)
        if audio_dir:
            cleanup(audio_dir)
    else:
        reporter.info(f"임시 폴더를 남겨둡니다: {video_dir}")

    return output_path
