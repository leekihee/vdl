"""실제 Chromium 으로 확인하는 탐지 테스트."""

from __future__ import annotations

import pytest

from vdl.config import Config
from vdl.detect.browser_sniff import sniff_page
from vdl.models import MediaKind

from .local_server import serve

HTML = "text/html; charset=utf-8"
PLAYER = "<html><button onclick=\"fetch('/hls/x.m3u8')\">재생</button></html>".encode()
ROUTES = {
    "/frame": (200, HTML, b"<html><a href='/lost'>play list</a>"
                          b"<iframe src='/inner' width=600 height=400></iframe></html>"),
    "/inner": (200, HTML, PLAYER),
    "/lost": (200, HTML, b"<html>wrong page</html>"),
    "/hls/x.m3u8": (200, "application/vnd.apple.mpegurl", b"#EXTM3U\n"),
    "/octet": (200, HTML, b"<html><script>fetch('/api/stream?id=1')</script></html>"),
    "/api/stream": (200, "application/octet-stream", b"#EXTM3U\n#EXT-X-VERSION:3\n"),
    "/none": (200, HTML, b"<html>nothing</html>"),
}


@pytest.fixture
def config(tmp_path):
    return Config.create(output_dir=tmp_path, browser_wait=3)


async def test_play_button_inside_iframe_is_pressed(config):
    with serve(ROUTES) as (base, _):
        result = await sniff_page(f"{base}/frame", config)
    assert [s.url for s in result.sources] == [f"{base}/hls/x.m3u8"]


async def test_manifest_without_extension_is_recognised_by_body(config):
    with serve(ROUTES) as (base, _):
        result = await sniff_page(f"{base}/octet", config)
    assert [s.kind for s in result.sources] == [MediaKind.HLS]
    assert result.sources[0].context.origin_url == result.sources[0].url


async def test_page_without_video_yields_nothing(config):
    with serve(ROUTES) as (base, _):
        result = await sniff_page(f"{base}/none", config)
    assert result.sources == ()
