"""단일 파일 다운로더 테스트 (무결성, 재시도, 분할)."""

from __future__ import annotations

import httpx
import pytest

from vdl import http_client
from vdl.config import Config
from vdl.download.direct import download_direct
from vdl.errors import DownloadError

BODY = bytes(range(256)) * 40_000  # 약 10MB


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(http_client, "backoff_delay", lambda _attempt: 0.0)


def ranged(body: bytes, request: httpx.Request) -> httpx.Response:
    raw = request.headers.get("range")
    if not raw:
        return httpx.Response(200, content=body, headers={"accept-ranges": "bytes"})
    start, _, end = raw.removeprefix("bytes=").partition("-")
    first = int(start)
    last = min(int(end) if end else len(body) - 1, len(body) - 1)
    return httpx.Response(
        206,
        content=body[first : last + 1],
        headers={"content-range": f"bytes {first}-{last}/{len(body)}"},
    )


async def fetch(handler, target, **overrides):
    config = Config.create(output_dir=target.parent, retries=3, **overrides)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await download_direct(
            "https://x.test/a.mp4", client=client, config=config, output_path=target
        )


async def test_leftover_part_of_another_video_is_not_mixed_in(tmp_path):
    target = tmp_path / "same title.mp4"
    (tmp_path / "same title.mp4.part").write_bytes(b"A" * 100)
    await fetch(lambda r: ranged(BODY, r), target)
    assert target.read_bytes() == BODY


async def test_large_file_is_split_and_reassembled(tmp_path):
    ranges: list[str | None] = []

    def handler(request):
        ranges.append(request.headers.get("range"))
        return ranged(BODY, request)

    target = tmp_path / "a.mp4"
    await fetch(handler, target)
    assert target.read_bytes() == BODY
    assert len(ranges) >= 3
    assert [p.name for p in tmp_path.iterdir()] == ["a.mp4"]


async def test_dropped_connection_is_retried(tmp_path):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] in (2, 3):
            raise httpx.ReadError("dropped")
        return ranged(BODY, request)

    target = tmp_path / "a.mp4"
    await fetch(handler, target)
    assert target.read_bytes() == BODY


async def test_server_without_range_is_retried_from_start(tmp_path):
    calls = {"n": 0}

    def handler(_request):
        calls["n"] += 1
        if calls["n"] == 2:
            raise httpx.ReadError("dropped")
        return httpx.Response(200, content=BODY)

    target = tmp_path / "a.mp4"
    await fetch(handler, target)
    assert target.read_bytes() == BODY


async def test_truncated_body_is_not_reported_as_success(tmp_path):
    def handler(_request):
        return httpx.Response(200, content=b"x" * 400, headers={"content-length": "1000"})

    target = tmp_path / "a.mp4"
    with pytest.raises(DownloadError):
        await fetch(handler, target)
    assert not target.exists()


async def test_falls_back_to_one_connection_when_server_limits_them(tmp_path):
    import asyncio

    active = {"n": 0}

    async def handler(request):
        active["n"] += 1
        try:
            if active["n"] > 1:
                return httpx.Response(403)
            await asyncio.sleep(0.01)
            return ranged(BODY, request)
        finally:
            active["n"] -= 1

    target = tmp_path / "a.mp4"
    await fetch(handler, target)
    assert target.read_bytes() == BODY
