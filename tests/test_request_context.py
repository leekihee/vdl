"""요청 헤더 재사용 규칙 테스트."""

from __future__ import annotations

import httpx
import pytest
import respx

from vdl import http_client
from vdl.config import Config
from vdl.errors import DownloadError
from vdl.http_client import build_headers, request_bytes
from vdl.models import RequestContext

CTX = RequestContext(
    headers={
        "Cookie": "session=SECRET",
        "Authorization": "Bearer T",
        "Accept-Encoding": "gzip, deflate, br, zstd",
        "Range": "bytes=0-",
        "X-Player": "1",
    },
    page_url="https://site.test/watch",
    origin_url="https://cdn.site.test/a.m3u8",
)


@pytest.fixture
def config(tmp_path):
    return Config.create(output_dir=tmp_path, retries=1)


def test_credentials_stay_on_the_host_that_received_them(config):
    same = build_headers(config, CTX, url="https://cdn.site.test/seg.ts")
    assert same["cookie"] == "session=SECRET"
    assert same["authorization"] == "Bearer T"

    other = build_headers(config, CTX, url="https://other.test/seg.ts")
    assert "cookie" not in other and "authorization" not in other
    assert other["x-player"] == "1"
    assert other["referer"] == "https://site.test/watch"


def test_credentials_are_not_sent_over_downgraded_http(config):
    headers = build_headers(config, CTX, url="http://cdn.site.test/seg.ts")
    assert "cookie" not in headers


def test_undecodable_encodings_and_old_range_are_not_replayed(config):
    headers = build_headers(config, CTX, url="https://cdn.site.test/seg.ts")
    assert "accept-encoding" not in headers
    assert "range" not in headers


@respx.mock
async def test_range_ignored_by_server_is_sliced(config):
    respx.get("https://a.test/f").mock(
        return_value=httpx.Response(200, content=b"0123456789")
    )
    async with httpx.AsyncClient() as client:
        data = await request_bytes(
            client, "https://a.test/f", config=config, byte_range=(3, 4)
        )
    assert data == b"3456"


@respx.mock
async def test_short_range_reply_is_an_error(config, monkeypatch):
    monkeypatch.setattr(http_client, "backoff_delay", lambda _a: 0.0)
    respx.get("https://a.test/f").mock(return_value=httpx.Response(206, content=b"01"))
    async with httpx.AsyncClient() as client:
        with pytest.raises(DownloadError):
            await request_bytes(
                client, "https://a.test/f", config=config, byte_range=(0, 4)
            )
