"""선택된 스트림을 임시 폴더로 옮겨 담는 단계.

VOD, 라이브, 통짜 파일이라는 차이를 여기서 흡수하고, 뒤의 병합 단계에는
언제나 같은 모양(MediaFiles)을 넘긴다.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from .config import Config
from .download.direct import download_direct
from .download.live import LiveCallback, LiveProgress, LiveRecorder, Recording
from .download.mux import MediaFiles
from .download.segments import download_parts, drop_if_empty, work_dir_for
from .errors import DownloadError
from .manifest.loader import ResolvedSegments, StreamInfo, resolve_segments
from .models import AudioTrack, MediaKind, RequestContext, Segment, Variant
from .progress import Reporter


@dataclass(frozen=True, slots=True)
class Transfer:
    """받는 동안 필요한 도구 묶음."""

    client: httpx.AsyncClient
    config: Config
    reporter: Reporter
    context: RequestContext
    output_path: Path
    stop: asyncio.Event
    live_seconds: float | None = None


async def fetch_media(
    info: StreamInfo,
    variant: Variant | None,
    audio_track: AudioTrack | None,
    job: Transfer,
) -> MediaFiles:
    """영상과 음성을 임시 폴더에 받는다. variant 가 None 이면 음성만."""
    if info.source.kind is MediaKind.DIRECT:
        return await _fetch_file(variant.url if variant else info.source.url, info, job)

    resolved = await resolve_segments(
        info, variant, audio_track, job.client, job.config
    )
    if resolved.is_live and info.source.kind is MediaKind.HLS:
        return await _record(variant, audio_track, job)
    return await _fetch_vod(resolved, job)


async def fetch_whole_file(
    url: str, label: str, target: Path, job: Transfer, size: int = 0
) -> Path:
    async with job.reporter.track_direct(label, size) as update:
        return await download_direct(
            url,
            client=job.client,
            config=job.config,
            output_path=target,
            context=job.context,
            on_progress=update,
        )


async def _fetch_file(url: str, info: StreamInfo, job: Transfer) -> MediaFiles:
    """후처리가 필요한 단일 파일. 같은 주소면 같은 폴더라 이어받을 수 있다."""
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    work_dir = job.output_path.parent / f".vdl-{job.output_path.stem}-src-{digest}"
    target = work_dir / "source.bin"
    if not target.exists():  # 있으면 지난번에 다 받고 후처리에서 멈춘 것이다
        await fetch_whole_file(
            url, job.output_path.name, target, job, info.source.content_length or 0
        )
    return MediaFiles(work_dir=work_dir, video=(target,))


async def _fetch_vod(resolved: ResolvedSegments, job: Transfer) -> MediaFiles:
    work_dir = work_dir_for((*resolved.video, *resolved.audio), job.output_path)
    try:
        video = await _fetch_track("영상", resolved.video, work_dir / "video", job)
        audio = await _fetch_track("오디오", resolved.audio, work_dir / "audio", job)
    except DownloadError:
        drop_if_empty(work_dir)
        raise
    return MediaFiles(work_dir, video, audio, duration=resolved.duration)


async def _fetch_track(
    label: str, segments: tuple[Segment, ...], folder: Path, job: Transfer
) -> tuple[Path, ...]:
    if not segments:
        return ()
    if len(segments) == 1 and segments[0].byte_range is None and not segments[0].key:
        # 파일 하나가 통째로 한 화질인 경우. 나눠 받고 이어받을 수 있다.
        target = folder / "whole.bin"
        if not target.exists():
            await fetch_whole_file(segments[0].url, label, target, job)
        return (target,)

    async with job.reporter.track_segments(label, len(segments)) as update:
        return await download_parts(
            segments,
            client=job.client,
            config=job.config,
            work_dir=folder,
            context=job.context,
            on_progress=update,
        )


async def _record(
    variant: Variant | None, audio_track: AudioTrack | None, job: Transfer
) -> MediaFiles:
    """라이브를 녹화한다. 음성이 따로 있으면 둘을 동시에 따라간다."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work_dir = job.output_path.parent / f".vdl-{job.output_path.stem}-live-{stamp}"

    tracks = {
        name: track.url
        for name, track in (("video", variant), ("audio", audio_track))
        if track is not None
    }
    async with job.reporter.track_live(job.live_seconds) as update:
        callback_for = _merged_progress(update)
        results = await _gather_or_cancel(
            {
                name: asyncio.create_task(
                    LiveRecorder(
                        url,
                        client=job.client,
                        config=job.config,
                        context=job.context,
                        work_dir=work_dir / name,
                        stop=job.stop,
                        limit=job.live_seconds,
                        on_progress=callback_for(name),
                    ).run()
                )
                for name, url in tracks.items()
            }
        )

    for name, recording in results.items():
        if recording.missed:
            job.reporter.warn(f"{name}: 조각 {recording.missed}개를 놓쳤습니다.")
    return MediaFiles(
        work_dir=work_dir,
        video=results["video"].parts if "video" in results else (),
        audio=results["audio"].parts if "audio" in results else (),
        duration=max(r.seconds for r in results.values()),
        keep_timestamps=len(results) > 1,
        is_live=True,
    )


def _merged_progress(update: LiveCallback) -> Callable[[str], LiveCallback]:
    """트랙별 진행 상황을 하나로 합쳐 알린다."""
    latest: dict[str, LiveProgress] = {}

    def callback_for(name: str) -> LiveCallback:
        def on_progress(state: LiveProgress) -> None:
            latest[name] = state
            update(
                LiveProgress(
                    seconds=max(s.seconds for s in latest.values()),
                    downloaded_bytes=sum(s.downloaded_bytes for s in latest.values()),
                    missed=sum(s.missed for s in latest.values()),
                )
            )

        return on_progress

    return callback_for


async def _gather_or_cancel(
    tasks: dict[str, asyncio.Task[Recording]],
) -> dict[str, Recording]:
    """하나가 실패하면 나머지도 멈춘다."""
    try:
        return dict(zip(tasks, await asyncio.gather(*tasks.values())))
    except BaseException:
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        raise
