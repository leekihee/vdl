"""소스가 여러 개일 때 요청한 화질의 소스를 고르는지 확인한다."""

from __future__ import annotations

import pytest

from vdl.config import Config
from vdl.http_client import open_client
from vdl.pipeline import DownloadRequest, inspect
from vdl.progress import Reporter

from .local_server import serve

HTML = "text/html; charset=utf-8"
M3U8 = "application/vnd.apple.mpegurl"


def media(name: str, count: int = 5, end: bool = True) -> tuple[int, str, bytes]:
    lines = [f"#EXTINF:4,\n/{name}/{i}.ts" for i in range(count)]
    tail = ["#EXT-X-ENDLIST"] if end else []
    text = "\n".join(["#EXTM3U", "#EXT-X-TARGETDURATION:4", *lines, *tail])
    return 200, M3U8, text.encode()


def master(**heights: int) -> tuple[int, str, bytes]:
    lines = [
        f"#EXT-X-STREAM-INF:BANDWIDTH={h * 1000},RESOLUTION={h * 16 // 9}x{h}\n/{name}.m3u8"
        for name, h in heights.items()
    ]
    return 200, M3U8, "\n".join(["#EXTM3U", *lines]).encode()


def page(*paths: str) -> tuple[int, str, bytes]:
    return 200, HTML, f"<script>var s={list(paths)}</script>".encode()


def segments(name: str, size: int) -> dict:
    return {f"/{name}/{i}.ts": (200, "video/mp2t", b"x" * size) for i in range(5)}


async def chosen(tmp_path, routes, quality: str = "best", **request) -> str:
    config = Config.create(output_dir=tmp_path, retries=0)
    with serve(routes) as (base, _):
        async with open_client(config) as client:
            wanted = DownloadRequest(
                url=base + "/page", quality=quality, skip_browser=True, **request
            )
            result = await inspect(wanted, client, config, Reporter(quiet=True))
    assert result.detection.best is result.source or "source_index" in request
    return result.source.url.removeprefix(base)


# 화질마다 마스터가 따로 있는 페이지
SPLIT = {
    "/page": page("/m480.m3u8", "/m1080.m3u8", "/m720.m3u8"),
    "/m480.m3u8": master(v480=480),
    "/m720.m3u8": master(v720=720),
    "/m1080.m3u8": master(v1080=1080),
    "/v480.m3u8": media("a"),
    "/v720.m3u8": media("b"),
    "/v1080.m3u8": media("c"),
}


@pytest.mark.parametrize(
    "quality, expected",
    [("best", "/m1080.m3u8"), ("720p", "/m720.m3u8"), ("worst", "/m480.m3u8")],
)
async def test_one_master_per_quality(tmp_path, quality, expected):
    assert await chosen(tmp_path, SPLIT, quality) == expected


async def test_explicit_source_number_wins(tmp_path):
    assert await chosen(tmp_path, SPLIT, source_index=1) == "/m480.m3u8"


@pytest.mark.parametrize("quality", ["best", "worst"])
async def test_master_beats_its_own_child(tmp_path, quality):
    routes = {
        "/page": page("/low.m3u8", "/all.m3u8"),
        "/all.m3u8": master(high=1080, low=360),
        "/low.m3u8": media("low"),
        "/high.m3u8": media("high"),
    }
    assert await chosen(tmp_path, routes, quality) == "/all.m3u8"


async def test_live_master_beats_its_own_child(tmp_path):
    routes = {
        "/page": page("/low.m3u8", "/all.m3u8"),
        "/all.m3u8": master(high=1080, low=360),
        "/low.m3u8": media("low", end=False),
        "/high.m3u8": media("high", end=False),
    }
    assert await chosen(tmp_path, routes) == "/all.m3u8"


async def test_plain_playlists_are_compared_by_segment_size(tmp_path):
    routes = {
        "/page": page("/low.m3u8", "/high.m3u8", "/mid.m3u8"),
        "/low.m3u8": media("low"),
        "/mid.m3u8": media("mid"),
        "/high.m3u8": media("high"),
        **segments("low", 100),
        **segments("mid", 500),
        **segments("high", 900),
    }
    assert await chosen(tmp_path, routes) == "/high.m3u8"


async def test_a_different_video_is_never_chosen(tmp_path):
    routes = {
        "/page": page("/main.m3u8", "/other.m3u8", "/dead.m3u8"),
        "/main.m3u8": master(v480=480),
        "/v480.m3u8": media("a", count=5),
        "/other.m3u8": master(v1080=1080),
        "/v1080.m3u8": media("b", count=9),
    }
    assert await chosen(tmp_path, routes) == "/main.m3u8"
