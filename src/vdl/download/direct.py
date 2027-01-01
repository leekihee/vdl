"""단일 파일(mp4 등) 직접 다운로드.

서버가 Range 를 지원하면 파일을 조각으로 나눠 세그먼트 다운로더에 맡긴다.
이어받기, 재시도, 길이 확인을 그쪽과 똑같이 누린다. 지원하지 않으면 연결
하나로 처음부터 받는다.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
from dataclasses import dataclass
from pathlib import Path

import httpx

from .. import http_client
from ..config import Config
from ..errors import DownloadError
from ..http_client import build_headers, describe_exception, status_hint
from ..models import RequestContext, Segment
from ..ratelimit import SHARED
from .mux import publish
from .segments import (
    DownloadProgress,
    ProgressCallback,
    cleanup,
    download_segments,
    drop_if_empty,
)

_MB = 1024 * 1024
_MIN_CHUNK = 4 * _MB
_MAX_CHUNK = 32 * _MB
_TARGET_CHUNKS = 200
# 파일 서버는 한 사람의 동시 연결을 적게 허용하는 경우가 많다
_MAX_CONNECTIONS = 4


@dataclass(frozen=True, slots=True)
class RemoteFile:
    """서버가 알려준 파일 정보."""

    size: int | None
    supports_range: bool
    etag: str | None = None


async def probe_file(
    client: httpx.AsyncClient,
    url: str,
    config: Config,
    context: RequestContext | None,
) -> RemoteFile:
    """첫 바이트만 요청해 크기와 Range 지원 여부를 알아본다.

    HEAD 는 막아두거나 틀린 값을 주는 서버가 있어 쓰지 않는다.
    """
    headers = {**build_headers(config, context, url=url), "range": "bytes=0-0"}
    try:
        async with client.stream("GET", url, headers=headers) as response:
            etag = response.headers.get("etag")
            if response.status_code == 206:
                total = response.headers.get("content-range", "").rpartition("/")[2]
                if total.isdigit():
                    return RemoteFile(int(total), True, etag)
            if response.status_code == 200:
                return RemoteFile(_declared_size(response), False, etag)
    except httpx.HTTPError:
        pass  # 본 요청에서 재시도하며 원인을 알려준다
    return RemoteFile(None, False)


def _declared_size(response: httpx.Response) -> int | None:
    """본문의 실제 길이. 압축 전송이면 알 수 없다."""
    if response.headers.get("content-encoding", "identity") != "identity":
        return None
    raw = response.headers.get("content-length", "")
    return int(raw) if raw.isdigit() else None


def _work_dir(url: str, remote: RemoteFile, output_path: Path) -> Path:
    """주소나 내용이 다르면 다른 폴더를 쓴다. 다른 영상과 섞이지 않는다."""
    key = f"{url}|{remote.size}|{remote.etag}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return output_path.parent / f".vdl-{output_path.stem}-{digest}"


def _split(url: str, size: int) -> tuple[Segment, ...]:
    chunk = min(_MAX_CHUNK, max(_MIN_CHUNK, math.ceil(size / _TARGET_CHUNKS)))
    return tuple(
        Segment(index=i, url=url, byte_range=(start, min(chunk, size - start)))
        for i, start in enumerate(range(0, size, chunk))
    )


async def download_direct(
    url: str,
    *,
    client: httpx.AsyncClient,
    config: Config,
    output_path: Path,
    context: RequestContext | None = None,
    on_progress: ProgressCallback | None = None,
) -> Path:
    """단일 미디어 파일을 받는다. 가능하면 나눠 받고 이어받는다."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    remote = await probe_file(client, url, config, context)
    work_dir = _work_dir(url, remote, output_path)

    if remote.supports_range and remote.size:
        received = await _download_chunks(
            url, remote.size, client, config, work_dir, context, on_progress
        )
    else:
        received = await _download_stream(
            url, client, config, work_dir, context, on_progress
        )

    final = publish(received, output_path)
    cleanup(work_dir)
    return final


async def _download_chunks(
    url: str,
    size: int,
    client: httpx.AsyncClient,
    config: Config,
    work_dir: Path,
    context: RequestContext | None,
    on_progress: ProgressCallback | None,
) -> Path:
    def _in_bytes(progress: DownloadProgress) -> None:
        if on_progress:
            on_progress(
                DownloadProgress(
                    completed=progress.downloaded_bytes,
                    total=size,
                    downloaded_bytes=progress.downloaded_bytes,
                    skipped=progress.skipped,
                    fresh_bytes=progress.fresh_bytes,
                )
            )

    connections = min(config.concurrency, _MAX_CONNECTIONS)
    while True:
        try:
            return await download_segments(
                _split(url, size),
                client=client,
                config=config,
                work_dir=work_dir,
                context=context,
                on_progress=_in_bytes,
                concurrency=connections,
                consume=True,
            )
        except DownloadError:
            if connections == 1:
                raise
            # 동시 연결을 막는 서버일 수 있다. 받은 조각은 두고 하나씩 받는다.
            connections = 1


async def _download_stream(
    url: str,
    client: httpx.AsyncClient,
    config: Config,
    work_dir: Path,
    context: RequestContext | None,
    on_progress: ProgressCallback | None,
) -> Path:
    """Range 를 지원하지 않는 서버. 끊기면 처음부터 다시 받는다."""
    work_dir.mkdir(parents=True, exist_ok=True)
    target = work_dir / "stream.bin"
    last_error = "알 수 없는 오류"

    for attempt in range(config.retries + 1):
        try:
            await _stream_once(url, client, config, target, context, on_progress)
            return target
        except httpx.HTTPError as exc:
            last_error = describe_exception(exc)
        except _Retryable as exc:
            last_error = str(exc)
        if attempt < config.retries:
            await asyncio.sleep(http_client.backoff_delay(attempt))

    cleanup(work_dir)
    raise DownloadError(
        f"{config.retries + 1}번 시도했지만 실패했습니다 ({last_error}): {url}",
        hint="이 서버는 이어받기를 지원하지 않아 매번 처음부터 받습니다.",
    )


class _Retryable(Exception):
    """다시 시도해 볼 만한 실패."""


async def _stream_once(
    url: str,
    client: httpx.AsyncClient,
    config: Config,
    target: Path,
    context: RequestContext | None,
    on_progress: ProgressCallback | None,
) -> None:
    headers = build_headers(config, context, url=url)
    async with client.stream("GET", url, headers=headers) as response:
        status = response.status_code
        if status in http_client.RETRY_STATUS:
            raise _Retryable(f"HTTP {status}")
        if status >= 400:
            drop_if_empty(target.parent)
            raise DownloadError(
                f"파일을 받지 못했습니다 (HTTP {status}): {url}",
                hint=status_hint(status),
            )

        expected = _declared_size(response)
        received = 0
        with target.open("wb") as out:
            async for chunk in response.aiter_bytes():
                out.write(chunk)
                received += len(chunk)
                if on_progress:
                    on_progress(
                        DownloadProgress(received, expected or 0, received, 0, received)
                    )
                await SHARED.consume(len(chunk))

    if received == 0 or (expected is not None and received != expected):
        raise _Retryable(f"{expected}바이트 중 {received}바이트만 왔습니다")
