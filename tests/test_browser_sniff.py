"""실제 Chromium 으로 확인하는 탐지 테스트."""

from __future__ import annotations

import pytest

from vdl.config import Config
from vdl.detect.browser_sniff import sniff_page
from vdl.detect.orchestrator import detect
from vdl.http_client import open_client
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


async def test_manifests_written_in_the_rendered_page_are_found(config):
    """브라우저가 광고 영상만 요청해도 페이지에 적힌 m3u8 을 놓치지 않는다."""
    script = (
        "<script>fetch('/promo.mp4'); var media=["
        r'{"u":"BASE\/gone.m3u8"},{"u":"BASE\/hls\/x.m3u8"}]</script>'
    )

    def watch(handler):
        base = f"http://{handler.headers['host']}".replace("/", r"\/")
        return 200, HTML, f"<html>{script.replace('BASE', base)}</html>".encode()

    routes = {**ROUTES, "/watch": watch, "/promo.mp4": (200, "video/mp4", b"x" * 10)}
    with serve(routes) as (base, _):
        async with open_client(config) as client:
            result = await detect(f"{base}/watch", client, config, force_browser=True)
    assert [s.url for s in result.sources] == [f"{base}/hls/x.m3u8", f"{base}/promo.mp4"]
