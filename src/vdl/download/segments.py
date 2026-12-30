"""병렬 세그먼트 다운로더.

세그먼트를 임시 폴더에 개별 파일로 받아두고, 전부 모이면 순서대로 이어붙인다.
중간에 끊겨도 이미 받은 조각은 그대로 남아 다음 실행에서 건너뛴다 — 이삿짐을
박스 단위로 옮기는 것과 같아서, 몇 박스 옮기다 멈춰도 처음부터 다시 하지 않는다.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

import httpx

from ..config import Config
from ..errors import DownloadError
from ..http_client import request_bytes
from ..models import RequestContext, Segment
from .decrypt import KeyCache

ProgressCallback = Callable[["DownloadProgress"], None]

_PART_SUFFIX = ".part"
_DONE_SUFFIX = ".seg"


@dataclass(frozen=True, slots=True)
class DownloadProgress:
    """진행 상황 한 장면."""

    completed: int
    total: int
    downloaded_bytes: int
    skipped: int

    @property
    def ratio(self) -> float:
        return self.completed / self.total if self.total else 0.0


def work_dir_for(segments: Sequence[Segment], output_path: Path) -> Path:
    """이 다운로드 전용 임시 폴더 경로를 만든다.

    같은 스트림을 다시 받으면 같은 폴더가 나와야 이어받기가 된다.
    """
    if not segments:
        raise DownloadError("세그먼트 목록이 비어 있습니다.")

    fingerprint = hashlib.sha256(
        f"{segments[0].url}|{segments[-1].url}|{len(segments)}".encode("utf-8")
    ).hexdigest()[:16]
    return output_path.parent / f".vdl-{output_path.stem}-{fingerprint}"


async def _fetch_one(
    segment: Segment,
    *,
    client: httpx.AsyncClient,
    config: Config,
    context: RequestContext | None,
    keys: KeyCache,
    target: Path,
) -> int:
    """세그먼트 하나를 받아 복호화하고 파일로 쓴다. 쓴 바이트 수를 돌려준다."""
    raw = await request_bytes(
        client,
        segment.url,
        config=config,
        context=context,
        byte_range=segment.byte_range,
    )
    data = await keys.decrypt(segment, raw, context)

    # 임시 이름으로 쓰고 나서 바꾼다. 도중에 끊겨도 반쪽짜리가 완료로 보이지 않는다.
    staging = target.with_suffix(_PART_SUFFIX)
    staging.write_bytes(data)
    staging.replace(target)
    return len(data)


async def download_segments(
    segments: Sequence[Segment],
    *,
    client: httpx.AsyncClient,
    config: Config,
    work_dir: Path,
    context: RequestContext | None = None,
    on_progress: ProgressCallback | None = None,
) -> Path:
    """세그먼트를 병렬로 받아 하나의 파일로 이어붙인다.

    돌려주는 값은 이어붙인 결과 파일 경로다.
    """
    if not segments:
        raise DownloadError("받을 세그먼트가 없습니다.")

    work_dir.mkdir(parents=True, exist_ok=True)
    keys = KeyCache(client, config)
    semaphore = asyncio.Semaphore(config.concurrency)

    total = len(segments)
    state = {"completed": 0, "bytes": 0, "skipped": 0}
    lock = asyncio.Lock()

    def _report() -> None:
        if on_progress:
            on_progress(
                DownloadProgress(
                    completed=state["completed"],
                    total=total,
                    downloaded_bytes=state["bytes"],
                    skipped=state["skipped"],
                )
            )

    async def _worker(segment: Segment) -> None:
        target = work_dir / f"{segment.index:06d}{_DONE_SUFFIX}"

        # 이미 받아둔 조각은 건너뛴다 (이어받기)
        if target.exists() and target.stat().st_size > 0:
            async with lock:
                state["completed"] += 1
                state["skipped"] += 1
                state["bytes"] += target.stat().st_size
                _report()
            return

        async with semaphore:
            written = await _fetch_one(
                segment,
                client=client,
                config=config,
                context=context,
                keys=keys,
                target=target,
            )

        async with lock:
            state["completed"] += 1
            state["bytes"] += written
            _report()

    _report()
    results = await asyncio.gather(
        *(_worker(segment) for segment in segments), return_exceptions=True
    )

    failures = [r for r in results if isinstance(r, BaseException)]
    if failures:
        first = failures[0]
        raise DownloadError(
            f"세그먼트 {len(failures)}개를 받지 못했습니다. 첫 오류: {first}",
            hint=(
                "다시 실행하면 이미 받은 조각은 건너뛰고 실패한 것만 받습니다. "
                "계속 실패하면 주소가 만료되었을 수 있으니 다시 탐지해 보세요."
            ),
        )

    return _concatenate(segments, work_dir)


def _concatenate(segments: Sequence[Segment], work_dir: Path) -> Path:
    """받아둔 조각들을 인덱스 순서대로 하나의 파일로 잇는다."""
    merged = work_dir / "merged.bin"
    staging = merged.with_suffix(_PART_SUFFIX)

    with staging.open("wb") as out:
        for segment in segments:
            piece = work_dir / f"{segment.index:06d}{_DONE_SUFFIX}"
            if not piece.exists():
                raise DownloadError(
                    f"조각이 사라졌습니다: {piece.name}",
                    hint="임시 폴더가 삭제되었을 수 있습니다. 다시 실행하세요.",
                )
            with piece.open("rb") as src:
                shutil.copyfileobj(src, out, length=1024 * 1024)

    staging.replace(merged)
    return merged


def cleanup(work_dir: Path) -> None:
    """임시 폴더를 지운다. 실패해도 예외를 올리지 않는다."""
    shutil.rmtree(work_dir, ignore_errors=True)
