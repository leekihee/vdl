"""라이브 녹화의 예외 상황 테스트."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from vdl import http_client
from vdl.config import Config
from vdl.download.live import LiveRecorder
from vdl.errors import DownloadError
from vdl.models import RequestContext

URL = "https://live.test/x.m3u8"


def playlist(first: int, names: list[str], end: bool = False) -> str:
    rows = "".join(f"#EXTINF:1,\n{n}\n" for n in names)
    tail = "#EXT-X-ENDLIST\n" if end else ""
    return f"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{first}\n{rows}{tail}"


async def record(tmp_path, monkeypatch, pages: list, missing: set[str] = frozenset()):
    monkeypatch.setattr(http_client, "backoff_delay", lambda _a: 0.0)
    replies = iter(pages)

    def handler(request):
        name = request.url.path.lstrip("/")
        if name == "x.m3u8":
            reply = next(replies)
            return reply if isinstance(reply, httpx.Response) else httpx.Response(200, text=reply)
        return httpx.Response(404) if name in missing else httpx.Response(200, text=f"[{name}]")

    config = Config.create(output_dir=tmp_path, retries=0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await LiveRecorder(
            URL, client=client, config=config, context=RequestContext(),
            work_dir=tmp_path / "w", stop=asyncio.Event(),
        ).run()
    return result, b"".join(p.read_bytes() for p in result.parts).decode()


async def test_joins_near_the_end_when_window_has_moved(tmp_path, monkeypatch):
    pages = [playlist(50, list("abcdef")), playlist(53, list("defg"), end=True)]
    result, body = await record(tmp_path, monkeypatch, pages)
    assert body == "[d][e][f][g]"
    assert result.seconds == 4


async def test_takes_everything_when_nothing_was_dropped_yet(tmp_path, monkeypatch):
    pages = [playlist(0, list("abcdef")), playlist(0, list("abcdef"), end=True)]
    _, body = await record(tmp_path, monkeypatch, pages)
    assert body == "[a][b][c][d][e][f]"


async def test_missing_segment_and_failed_refresh_do_not_stop_recording(
    tmp_path, monkeypatch
):
    pages = [
        playlist(0, list("ab")), httpx.Response(503), playlist(0, list("abc"), end=True)
    ]
    result, body = await record(tmp_path, monkeypatch, pages, missing={"b"})
    assert body == "[a][c]"
    assert (result.missed, result.seconds) == (1, 2)


async def test_sequence_restart_is_followed(tmp_path, monkeypatch):
    pages = [playlist(500, list("abc")), playlist(0, list("xy"), end=True)]
    _, body = await record(tmp_path, monkeypatch, pages)
    assert body == "[a][b][c][x][y]"


async def test_slightly_stale_playlist_is_not_a_restart(tmp_path, monkeypatch):
    pages = [
        playlist(100, list("abc")), playlist(99, list("zab")),
        playlist(101, list("bcd"), end=True),
    ]
    _, body = await record(tmp_path, monkeypatch, pages)
    assert body == "[a][b][c][d]"


async def test_nothing_received_is_an_error(tmp_path, monkeypatch):
    with pytest.raises(DownloadError):
        await record(
            tmp_path, monkeypatch, [playlist(0, ["a"], end=True)], missing={"a"}
        )


async def test_window_shorter_than_the_join_distance(tmp_path, monkeypatch):
    pages = [playlist(9, ["a"]), playlist(10, ["b"], end=True)]
    _, body = await record(tmp_path, monkeypatch, pages)
    assert body == "[a][b]"
