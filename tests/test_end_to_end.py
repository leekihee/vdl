"""실제 영상을 만들어 받고, ffprobe 와 전체 디코딩으로 결과를 확인한다."""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path

import pytest

from vdl.config import Config
from vdl.errors import FFmpegError
from vdl.ffmpeg_setup import find_ffmpeg
from vdl.http_client import open_client
from vdl.pipeline import DownloadRequest, inspect, run_download
from vdl.progress import Reporter

from .local_server import serve

try:
    FFMPEG = find_ffmpeg(None)
except FFmpegError:
    pytest.skip("ffmpeg 이 필요한 테스트", allow_module_level=True)

FFPROBE = str(Path(FFMPEG).with_name(Path(FFMPEG).name.replace("ffmpeg", "ffprobe")))
SECONDS = 8
H264 = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "50"]
AAC = ["-c:a", "aac"]


def ffmpeg(folder: Path, *args: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [FFMPEG, "-loglevel", "error", "-y", *args], cwd=folder, check=True, timeout=60
    )


def picture(seconds: int = SECONDS, size: str = "320x180") -> list[str]:
    return ["-f", "lavfi", "-i", f"testsrc=d={seconds}:r=25:s={size}"]


def sound(seconds: int = SECONDS) -> list[str]:
    return ["-f", "lavfi", "-i", f"sine=d={seconds}"]


def hls(kind: str = "mpegts", start: int = 0) -> list[str]:
    ext = "ts" if kind == "mpegts" else "m4s"
    return [
        "-f", "hls", "-hls_time", "2", "-hls_list_size", "0",
        "-hls_playlist_type", "vod", "-hls_segment_type", kind,
        "-start_number", str(start), "-hls_segment_filename", f"s%d.{ext}",
    ]


def vtt(offset: int, start: str, end: str, text: str) -> str:
    return (
        f"WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:{900000 + offset * 90000},LOCAL:00:00:00.000\n\n"
        f"{start} --> {end}\n<v 화자>{text}</v>\n"
    )


@pytest.fixture(scope="session")
def site(tmp_path_factory) -> Path:
    """한 번만 만들어 모든 테스트가 나눠 쓰는 영상 모음."""
    root = tmp_path_factory.mktemp("site")
    ffmpeg(root, *picture(), *sound(), *H264, *AAC, "plain.mp4")
    ffmpeg(root / "ts", "-i", "../plain.mp4", "-c", "copy", *hls(start=10), "v.m3u8")

    sep = root / "sep"
    ffmpeg(sep / "v", "-i", "../../plain.mp4", "-an", "-c", "copy", *hls("fmp4"), "v.m3u8")
    ffmpeg(sep / "a", "-i", "../../plain.mp4", "-vn", "-c", "copy", *hls("fmp4"), "a.m3u8")
    (sep / "t").mkdir()
    (sep / "t" / "0.vtt").write_text(
        vtt(0, "00:01.000", "00:02.000", "첫 줄"), encoding="utf-8")
    (sep / "t" / "1.vtt").write_text(
        vtt(4, "00:01.000", "00:02.000", "둘째 줄"), encoding="utf-8")
    (sep / "t" / "t.m3u8").write_text(
        "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\n0.vtt\n#EXTINF:4,\n1.vtt\n"
        "#EXT-X-ENDLIST\n")
    (sep / "master.m3u8").write_text(
        '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="ko",LANGUAGE="ko",'
        'DEFAULT=YES,URI="a/a.m3u8"\n'
        '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="s",NAME="ko",LANGUAGE="ko-KR",'
        'URI="t/t.m3u8"\n'
        '#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=320x180,AUDIO="a",'
        'SUBTITLES="s"\nv/v.m3u8\n')

    ffmpeg(root / "ad", *picture(2), *sound(2), *H264, *AAC, *hls("fmp4"), "ad.m3u8")
    main = root / "mixed"
    ffmpeg(main, "-i", "../plain.mp4", "-c", "copy", *hls("fmp4"), "m.m3u8")
    (main / "broken.m3u8").write_text(
        '#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-MAP:URI="init.mp4"\n'
        "#EXTINF:2,\ns0.m4s\n#EXTINF:2,\ns1.m4s\n#EXT-X-DISCONTINUITY\n"
        '#EXT-X-MAP:URI="../ad/init.mp4"\n#EXTINF:2,\n../ad/s0.m4s\n'
        '#EXT-X-DISCONTINUITY\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:2,\ns2.m4s\n'
        "#EXTINF:2,\ns3.m4s\n#EXT-X-ENDLIST\n")

    ffmpeg(root / "dash", "-i", "../plain.mp4", "-map", "0", "-c", "copy",
           "-seg_duration", "2", "-f", "dash", "m.mpd")
    ffmpeg(root / "opus", *picture(), *sound(), *H264, "-c:a", "libopus",
           *hls("fmp4"), "v.m3u8")
    (root / "watch.html").write_text(
        '<html><title>강의</title><video><source src="/plain.mp4">'
        '<track kind="subtitles" srclang="ko" src="/sep/t/0.vtt"></video></html>',
        encoding="utf-8")
    return root


async def run(root: Path, out: Path, path: str, routes=None, stop=None, **request):
    config = Config.create(output_dir=out, retries=1)
    quiet = Reporter(quiet=True)
    with serve(routes, root=root) as (base, seen):
        async with open_client(config) as client:
            wanted = DownloadRequest(url=base + path, skip_browser=True, **request)
            inspection = await inspect(wanted, client, config, quiet)
            result = await run_download(wanted, inspection, client, config, quiet, stop)
    leftovers = [p.name for p in out.iterdir() if p.name.startswith(".vdl-")]
    assert leftovers == []
    return result, seen


def probe(path: Path) -> dict:
    raw = subprocess.run(
        [FFPROBE, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        capture_output=True, check=True, timeout=60,
    ).stdout
    return json.loads(raw)


def check(path: Path, kinds: list[str], seconds: float, slack: float = 0.4) -> dict:
    info = probe(path)
    assert sorted(s["codec_type"] for s in info["streams"]) == sorted(kinds)
    assert float(info["format"]["duration"]) == pytest.approx(seconds, abs=slack)
    decoded = subprocess.run(
        [FFMPEG, "-v", "error", "-i", str(path), "-f", "null", "-"],
        capture_output=True, timeout=60,
    )
    assert (decoded.returncode, decoded.stderr) == (0, b"")
    return info


AV = ["video", "audio"]


async def test_ts_playlist(site, tmp_path):
    path, _ = await run(site, tmp_path, "/ts/v.m3u8")
    check(path, AV, SECONDS)


async def test_separate_audio_with_subtitle_file(site, tmp_path):
    path, _ = await run(site, tmp_path, "/sep/master.m3u8", subtitles="file")
    check(path, AV, SECONDS)
    srt = (tmp_path / f"{path.stem}.ko-KR.srt").read_text(encoding="utf-8")
    assert "00:00:01,000 --> 00:00:02,000\n첫 줄" in srt
    assert "00:00:05,000 --> 00:00:06,000\n둘째 줄" in srt


@pytest.mark.parametrize("container", [".mp4", ".mkv"])
async def test_embedded_subtitles(site, tmp_path, container):
    path, _ = await run(
        site, tmp_path, "/sep/master.m3u8", subtitles="embed", container=container)
    assert path.suffix == container
    info = check(path, [*AV, "subtitle"], SECONDS)
    subtitle = next(s for s in info["streams"] if s["codec_type"] == "subtitle")
    assert subtitle["tags"]["language"] == "kor"


async def test_subtitle_language_filter(site, tmp_path):
    path, _ = await run(site, tmp_path, "/sep/master.m3u8",
                        subtitles="embed", subtitle_languages=("en",))
    check(path, AV, SECONDS)


async def test_playlist_with_different_init_sections(site, tmp_path):
    path, _ = await run(site, tmp_path, "/mixed/broken.m3u8")
    check(path, AV, 10)


async def test_dash(site, tmp_path):
    path, _ = await run(site, tmp_path, "/dash/m.mpd")
    check(path, AV, SECONDS)


async def test_dash_with_two_periods(site, tmp_path):
    text = (site / "dash" / "m.mpd").read_text(encoding="utf-8")
    start, end = text.index("<Period"), text.index("</Period>") + len("</Period>")
    head = text[start : text.index(">", start) + 1]
    period = text[start:end].replace(head, '<Period duration="PT8.0S">')
    doubled = (text[:start] + period + period + text[end:]).replace(
        'mediaPresentationDuration="PT8.0S"', 'mediaPresentationDuration="PT16.0S"')
    routes = {"/dash/two.mpd": (200, "application/dash+xml", doubled.encode())}
    path, _ = await run(site, tmp_path, "/dash/two.mpd", routes)
    check(path, AV, 16)


async def test_dash_whole_file_representation(site, tmp_path):
    mpd = (
        '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" mediaPresentationDuration="PT8S">'
        '<Period><AdaptationSet mimeType="video/mp4"><Representation id="v" '
        'bandwidth="1" width="320" height="180"><BaseURL>/plain.mp4</BaseURL>'
        "<SegmentBase/></Representation></AdaptationSet></Period></MPD>"
    )
    routes = {"/whole.mpd": (200, "application/dash+xml", mpd.encode())}
    path, _ = await run(site, tmp_path, "/whole.mpd", routes)
    check(path, AV, SECONDS)


async def test_non_aac_audio(site, tmp_path):
    path, _ = await run(site, tmp_path, "/opus/v.m3u8")
    check(path, AV, SECONDS)


async def test_direct_file_from_page_with_track_subtitle(site, tmp_path):
    path, _ = await run(site, tmp_path, "/watch.html", subtitles="file")
    assert path.name == "강의.mp4"
    assert path.read_bytes() == (site / "plain.mp4").read_bytes()
    assert (tmp_path / "강의.ko.srt").exists()


@pytest.mark.parametrize("fmt", [".m4a", ".mp3"])
@pytest.mark.parametrize("path", ["/plain.mp4", "/ts/v.m3u8", "/sep/master.m3u8"])
async def test_audio_only(site, tmp_path, fmt, path):
    result, seen = await run(site, tmp_path, path, audio_format=fmt)
    assert result.suffix == fmt
    check(result, ["audio"], SECONDS)
    if "sep" in path:
        assert not any("/sep/v/" in url for url, _ in seen)  # 영상은 받지 않는다


class LivePlaylist:
    """시간이 지나면 조각이 하나씩 나타나는 라이브 흉내."""

    def __init__(self, names: list[str], first: int, init: str = "",
                 every: float = 0.8, end: bool = True) -> None:
        self._names, self._first, self._init = names, first, init
        self._every, self._end, self._began = every, end, None

    def __call__(self, _handler):
        now = time.monotonic()
        self._began = self._began or now
        count = min(3 + int((now - self._began) / self._every), len(self._names))
        window = range(max(0, count - 3), count)
        lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:1",
                 f"#EXT-X-MEDIA-SEQUENCE:{self._first + window[0]}"]
        lines += [f'#EXT-X-MAP:URI="{self._init}"'] if self._init else []
        for i in window:
            lines += ["#EXTINF:2,", self._names[i]]
        if self._end and count == len(self._names):
            lines.append("#EXT-X-ENDLIST")
        return 200, "application/vnd.apple.mpegurl", "\n".join(lines).encode()


TS_NAMES = [f"/ts/s{i}.ts" for i in range(10, 14)]


async def test_live_until_broadcast_ends(site, tmp_path):
    routes = {"/live.m3u8": LivePlaylist(TS_NAMES, first=100)}
    path, seen = await run(site, tmp_path, "/live.m3u8", routes)
    check(path, AV, 8)
    fetched = [url for url, _ in seen if url.endswith(".ts")]
    assert sorted(fetched) == sorted(TS_NAMES)  # 중복 없이 한 번씩


async def test_live_stops_at_time_limit(site, tmp_path):
    routes = {"/live.m3u8": LivePlaylist(TS_NAMES, first=100, end=False)}
    path, _ = await run(site, tmp_path, "/live.m3u8", routes, live_seconds=4)
    check(path, AV, 4)


async def test_live_stop_request_saves_what_was_recorded(site, tmp_path):
    routes = {"/live.m3u8": LivePlaylist(TS_NAMES, first=100, every=60, end=False)}
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(1.5, stop.set)
    path, _ = await run(site, tmp_path, "/live.m3u8", routes, stop=stop)
    check(path, AV, 6)


async def test_live_with_separate_audio_stays_in_sync(site, tmp_path):
    """음성이 영상보다 한 조각 늦게 시작해도 원래 시각이 지켜진다."""
    master = (
        '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="ko",DEFAULT=YES,'
        'URI="/la.m3u8"\n#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=320x180,AUDIO="a"\n'
        "/lv.m3u8\n"
    )
    routes = {
        "/live.m3u8": (200, "application/vnd.apple.mpegurl", master.encode()),
        "/lv.m3u8": LivePlaylist([f"/sep/v/s{i}.m4s" for i in range(4)], 100,
                                 "/sep/v/init.mp4"),
        "/la.m3u8": LivePlaylist([f"/sep/a/s{i}.m4s" for i in range(1, 4)], 101,
                                 "/sep/a/init.mp4"),
    }
    path, _ = await run(site, tmp_path, "/live.m3u8", routes)
    info = check(path, AV, 8)
    starts = {s["codec_type"]: float(s["start_time"]) for s in info["streams"]}
    assert starts["audio"] - starts["video"] == pytest.approx(2.0, abs=0.15)
