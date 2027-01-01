"""병렬 세그먼트 다운로더.

세그먼트를 임시 폴더에 개별 파일로 받아두고, 전부 모이면 순서대로 이어붙인다.
중간에 끊겨도 이미 받은 조각은 그대로 남아 다음 실행에서 건너뛴다 — 이삿짐을
박스 단위로 옮기는 것과 같아서, 몇 박스 옮기다 멈춰도 처음부터 다시 하지 않는다.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

import httpx

from ..config import Config
from ..errors import DownloadError
from ..http_client import BytesCallback, request_bytes
from ..models import RequestContext, Segment
from .decrypt import KeyCache

ProgressCallback = Callable[["DownloadProgress"], None]

_PART_SUFFIX = ".part"
_DONE_SUFFIX = ".seg"
_REPORT_INTERVAL = 0.1


@dataclass(frozen=True, slots=True)
class DownloadProgress:
    """진행 상황 한 장면."""

    completed: int
    total: int
    downloaded_bytes: int
    skipped: int
    fresh_bytes: int = 0  # 이번 실행에서 새로 받은 양 (속도 계산용)

    @property
    def ratio(self) -> float:
        return self.completed / self.total if self.total else 0.0


def work_dir_for(segments: Sequence[Segment], output_path: Path) -> Path:
    """이 다운로드 전용 임시 폴더 경로를 만든다.

    같은 스트림을 다시 받으면 같은 폴더가 나와야 이어받기가 된다.
    """
    if not segments:
        raise DownloadError("세그먼트 목록이 비어 있습니다.")

    digest = hashlib.sha256()
    for segment in segments:
        digest.update(f"{segment.url}|{segment.byte_range}\n".encode("utf-8"))
    return output_path.parent / f".vdl-{output_path.stem}-{digest.hexdigest()[:16]}"


def piece_path(work_dir: Path, index: int) -> Path:
    return work_dir / f"{index:06d}{_DONE_SUFFIX}"


async def fetch_piece(
    segment: Segment,
    *,
    client: httpx.AsyncClient,
    config: Config,
    context: RequestContext | None,
    keys: KeyCache,
    target: Path,
    on_bytes: BytesCallback | None = None,
) -> int:
    """세그먼트 하나를 받아 복호화하고 파일로 쓴다. 쓴 바이트 수를 돌려준다."""
    raw = await request_bytes(
        client,
        segment.url,
        config=config,
        context=context,
        byte_range=segment.byte_range,
        on_bytes=on_bytes,
    )
    data = await keys.decrypt(segment, raw, context)

    # 임시 이름으로 쓰고 나서 바꾼다. 도중에 끊겨도 반쪽짜리가 완료로 보이지 않는다.
    staging = target.with_suffix(_PART_SUFFIX)
    staging.write_bytes(data)
    staging.replace(target)
    return len(data)


class _Tally:
    """진행 상황 집계. 이벤트 루프 한 곳에서만 고치므로 잠금이 필요 없다."""

    def __init__(self, total: int, on_progress: ProgressCallback | None) -> None:
        self._total = total
        self._on_progress = on_progress
        self._completed = 0
        self._skipped = 0
        self._bytes = 0
        self._fresh = 0
        self._last_report = 0.0

    def report(self) -> None:
        self._last_report = time.monotonic()
        if self._on_progress:
            self._on_progress(
                DownloadProgress(
                    completed=self._completed,
                    total=self._total,
                    downloaded_bytes=self._bytes,
                    skipped=self._skipped,
                    fresh_bytes=self._fresh,
                )
            )

    def add_bytes(self, delta: int) -> None:
        self._bytes += delta
        self._fresh += delta
        if time.monotonic() - self._last_report >= _REPORT_INTERVAL:
            self.report()

    def finish_one(self, *, skipped_bytes: int | None = None) -> None:
        self._completed += 1
        if skipped_bytes is not None:
            self._skipped += 1
            self._bytes += skipped_bytes
        self.report()


async def _fetch_all(
    segments: Sequence[Segment],
    *,
    client: httpx.AsyncClient,
    config: Config,
    work_dir: Path,
    context: RequestContext | None,
    on_progress: ProgressCallback | None,
    concurrency: int | None,
) -> None:
    """빠진 조각을 병렬로 받는다. 이미 있는 조각은 건너뛴다."""
    if not segments:
        raise DownloadError("받을 세그먼트가 없습니다.")

    work_dir.mkdir(parents=True, exist_ok=True)
    keys = KeyCache(client, config)
    semaphore = asyncio.Semaphore(concurrency or config.concurrency)
    tally = _Tally(len(segments), on_progress)

    async def _worker(segment: Segment) -> None:
        target = piece_path(work_dir, segment.index)
        if target.exists() and target.stat().st_size > 0:
            tally.finish_one(skipped_bytes=target.stat().st_size)
            return
        async with semaphore:
            await fetch_piece(
                segment,
                client=client,
                config=config,
                context=context,
                keys=keys,
                target=target,
                on_bytes=tally.add_bytes,
            )
        tally.finish_one()

    tally.report()
    results = await asyncio.gather(
        *(_worker(segment) for segment in segments), return_exceptions=True
    )
    failures = [r for r in results if isinstance(r, BaseException)]
    if failures:
        drop_if_empty(work_dir)
        raise DownloadError(
            f"세그먼트 {len(failures)}개를 받지 못했습니다. 첫 오류: {failures[0]}",
            hint=(
                "다시 실행하면 이미 받은 조각은 건너뛰고 실패한 것만 받습니다. "
                "계속 실패하면 주소가 만료되었을 수 있으니 다시 탐지해 보세요."
            ),
        )


async def download_segments(
    segments: Sequence[Segment],
    *,
    client: httpx.AsyncClient,
    config: Config,
    work_dir: Path,
    context: RequestContext | None = None,
    on_progress: ProgressCallback | None = None,
    concurrency: int | None = None,
    consume: bool = False,
) -> Path:
    """세그먼트를 병렬로 받아 하나의 파일로 이어붙인다.

    consume=True 면 이어붙인 조각을 바로 지워 디스크를 두 배로 쓰지 않는다.
    """
    await _fetch_all(
        segments,
        client=client,
        config=config,
        work_dir=work_dir,
        context=context,
        on_progress=on_progress,
        concurrency=concurrency,
    )
    return await asyncio.to_thread(
        concatenate, segments, work_dir, "merged.bin", consume=consume
    )


async def download_parts(
    segments: Sequence[Segment],
    *,
    client: httpx.AsyncClient,
    config: Config,
    work_dir: Path,
    context: RequestContext | None = None,
    on_progress: ProgressCallback | None = None,
) -> tuple[Path, ...]:
    """세그먼트를 받아 초기화 조각이 바뀌는 지점마다 파일을 나눠 잇는다."""
    await _fetch_all(
        segments,
        client=client,
        config=config,
        work_dir=work_dir,
        context=context,
        on_progress=on_progress,
        concurrency=None,
    )
    return await asyncio.to_thread(join_parts, segments, work_dir)


def join_parts(segments: Sequence[Segment], work_dir: Path) -> tuple[Path, ...]:
    return tuple(
        concatenate(group, work_dir, f"part-{number:03d}.bin")
        for number, group in enumerate(split_at_init(segments))
    )


def split_at_init(segments: Sequence[Segment]) -> tuple[tuple[Segment, ...], ...]:
    """초기화 조각이 새로 나올 때마다 묶음을 나눈다.

    fMP4 는 초기화 조각이 다르면 그냥 이어붙일 수 없다. 광고가 끼어들거나
    DASH 구간(Period)이 바뀔 때 생기는 일이다.
    """
    groups: list[list[Segment]] = []
    for segment in segments:
        if not groups or segment.is_init:
            groups.append([])
        groups[-1].append(segment)
    return tuple(tuple(group) for group in groups)


def concatenate(
    segments: Sequence[Segment], work_dir: Path, name: str, *, consume: bool = False
) -> Path:
    """받아둔 조각들을 순서대로 하나의 파일로 잇는다."""
    merged = work_dir / name
    staging = merged.with_suffix(_PART_SUFFIX)

    with staging.open("wb") as out:
        for segment in segments:
            piece = piece_path(work_dir, segment.index)
            if not piece.exists():
                raise DownloadError(
                    f"조각이 사라졌습니다: {piece.name}",
                    hint="임시 폴더가 삭제되었을 수 있습니다. 다시 실행하세요.",
                )
            with piece.open("rb") as src:
                shutil.copyfileobj(src, out, length=1024 * 1024)
            if consume:
                piece.unlink()

    staging.replace(merged)
    return merged


def drop_if_empty(work_dir: Path) -> None:
    """아무것도 받지 못했으면 빈 폴더를 남기지 않는다."""
    try:
        work_dir.rmdir()
    except OSError:
        pass  # 받아둔 조각이 있으면 이어받기를 위해 남긴다


def cleanup(work_dir: Path) -> None:
    """임시 폴더를 지운다. 실패해도 예외를 올리지 않는다."""
    shutil.rmtree(work_dir, ignore_errors=True)
