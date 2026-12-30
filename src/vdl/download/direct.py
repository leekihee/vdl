"""단일 파일(mp4 등) 직접 다운로드.

세그먼트가 없으므로 Range 헤더로 이어받는다. 서버가 Range 를 지원하지 않으면
처음부터 다시 받는다.
"""

from __future__ import annotations

from pathlib import Path

import httpx

from ..config import Config
from ..errors import DownloadError
from ..http_client import build_headers
from ..models import RequestContext
from .segments import DownloadProgress, ProgressCallback

_CHUNK = 256 * 1024
_PART_SUFFIX = ".part"


async def _probe_size(
    client: httpx.AsyncClient,
    url: str,
    config: Config,
    context: RequestContext | None,
) -> tuple[int | None, bool]:
    """(전체 크기, Range 지원 여부) 를 알아본다."""
    try:
        response = await client.head(url, headers=build_headers(config, context))
    except httpx.HTTPError:
        return None, False

    if response.status_code >= 400:
        return None, False

    raw_size = response.headers.get("content-length")
    size = int(raw_size) if raw_size and raw_size.isdigit() else None
    supports_range = "bytes" in (response.headers.get("accept-ranges") or "").lower()
    return size, supports_range


async def download_direct(
    url: str,
    *,
    client: httpx.AsyncClient,
    config: Config,
    output_path: Path,
    context: RequestContext | None = None,
    on_progress: ProgressCallback | None = None,
) -> Path:
    """단일 미디어 파일을 받는다. 중단된 파일이 있으면 이어받는다."""
    staging = output_path.with_suffix(output_path.suffix + _PART_SUFFIX)
    staging.parent.mkdir(parents=True, exist_ok=True)

    total_size, supports_range = await _probe_size(client, url, config, context)

    already = staging.stat().st_size if staging.exists() else 0
    if already and not supports_range:
        # 이어받을 수 없으면 처음부터 다시
        staging.unlink()
        already = 0
    if total_size is not None and already >= total_size > 0:
        staging.replace(output_path)
        return output_path

    headers = build_headers(config, context)
    if already and supports_range:
        headers["range"] = f"bytes={already}-"

    downloaded = already

    def _report() -> None:
        if on_progress:
            on_progress(
                DownloadProgress(
                    completed=downloaded,
                    total=total_size or 0,
                    downloaded_bytes=downloaded,
                    skipped=already,
                )
            )

    _report()

    try:
        async with client.stream("GET", url, headers=headers) as response:
            if response.status_code == 416:
                # 이미 다 받은 상태. 서버가 범위를 거부한 것.
                staging.replace(output_path)
                return output_path
            if response.status_code >= 400:
                raise DownloadError(
                    f"파일을 받지 못했습니다 (HTTP {response.status_code}): {url}",
                    hint="주소가 만료되었거나 접근 권한이 없습니다.",
                )

            # 서버가 Range 를 무시하고 전체를 보내면 처음부터 쓴다
            append = response.status_code == 206 and already > 0
            if not append:
                downloaded = 0

            mode = "ab" if append else "wb"
            with staging.open(mode) as out:
                async for chunk in response.aiter_bytes(_CHUNK):
                    out.write(chunk)
                    downloaded += len(chunk)
                    _report()
    except httpx.HTTPError as exc:
        raise DownloadError(
            f"다운로드 중 연결이 끊겼습니다: {url}",
            hint=f"{type(exc).__name__}: {exc} — 다시 실행하면 이어받습니다.",
        ) from exc

    if downloaded == 0:
        raise DownloadError(f"받은 데이터가 없습니다: {url}")

    staging.replace(output_path)
    return output_path
