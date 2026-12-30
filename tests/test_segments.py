"""세그먼트 다운로더 테스트 (이어받기, 순서, 실패 처리)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from vdl.config import Config
from vdl.download.segments import (
    DownloadProgress,
    cleanup,
    download_segments,
    work_dir_for,
)
from vdl.errors import DownloadError
from vdl.models import EncryptionKey, Segment

BASE = "https://cdn.test/v"
KEY_BYTES = bytes(range(16))
IV = bytes(16)


def make_config(tmp_path: Path, **overrides) -> Config:
    return Config.create(output_dir=tmp_path, retries=0, concurrency=4, **overrides)


def plain_segments(count: int) -> tuple[Segment, ...]:
    return tuple(
        Segment(index=i, url=f"{BASE}/seg{i}.ts", duration=4.0) for i in range(count)
    )


def payload(i: int) -> bytes:
    return f"SEG{i:03d}-".encode() * 8


def mock_plain(count: int) -> None:
    for i in range(count):
        respx.get(f"{BASE}/seg{i}.ts").mock(
            return_value=httpx.Response(200, content=payload(i))
        )


@pytest.fixture
async def client():
    async with httpx.AsyncClient() as c:
        yield c


class TestDownloadSegments:
    @respx.mock
    async def test_downloads_and_concatenates_in_order(self, client, tmp_path):
        mock_plain(4)
        segments = plain_segments(4)
        config = make_config(tmp_path)
        work = tmp_path / "work"

        merged = await download_segments(
            segments, client=client, config=config, work_dir=work
        )

        expected = b"".join(payload(i) for i in range(4))
        assert merged.read_bytes() == expected

    @respx.mock
    async def test_progress_reports_reach_total(self, client, tmp_path):
        mock_plain(3)
        seen: list[DownloadProgress] = []
        config = make_config(tmp_path)

        await download_segments(
            plain_segments(3),
            client=client,
            config=config,
            work_dir=tmp_path / "work",
            on_progress=seen.append,
        )

        assert seen[-1].completed == 3
        assert seen[-1].total == 3
        assert seen[-1].ratio == 1.0

    @respx.mock
    async def test_failure_raises_download_error(self, client, tmp_path):
        respx.get(f"{BASE}/seg0.ts").mock(
            return_value=httpx.Response(200, content=payload(0))
        )
        respx.get(f"{BASE}/seg1.ts").mock(return_value=httpx.Response(404))
        config = make_config(tmp_path)

        with pytest.raises(DownloadError):
            await download_segments(
                plain_segments(2),
                client=client,
                config=config,
                work_dir=tmp_path / "work",
            )

    @respx.mock
    async def test_empty_segment_list_raises(self, client, tmp_path):
        with pytest.raises(DownloadError):
            await download_segments(
                (), client=client, config=make_config(tmp_path),
                work_dir=tmp_path / "work",
            )


class TestResume:
    @respx.mock
    async def test_second_run_skips_everything(self, client, tmp_path):
        mock_plain(4)
        segments = plain_segments(4)
        config = make_config(tmp_path)
        work = tmp_path / "work"

        await download_segments(
            segments, client=client, config=config, work_dir=work
        )
        first_call_count = respx.calls.call_count

        seen: list[DownloadProgress] = []
        await download_segments(
            segments,
            client=client,
            config=config,
            work_dir=work,
            on_progress=seen.append,
        )

        # 두 번째 실행에서는 네트워크 요청이 한 건도 추가되지 않아야 한다
        assert respx.calls.call_count == first_call_count
        assert seen[-1].skipped == 4

    @respx.mock
    async def test_partial_resume_fetches_only_missing(self, client, tmp_path):
        mock_plain(4)
        segments = plain_segments(4)
        config = make_config(tmp_path)
        work = tmp_path / "work"

        await download_segments(
            segments, client=client, config=config, work_dir=work
        )
        # 2번 조각만 지운다
        (work / "000002.seg").unlink()
        before = respx.calls.call_count

        seen: list[DownloadProgress] = []
        merged = await download_segments(
            segments,
            client=client,
            config=config,
            work_dir=work,
            on_progress=seen.append,
        )

        assert respx.calls.call_count == before + 1
        assert seen[-1].skipped == 3
        assert merged.read_bytes() == b"".join(payload(i) for i in range(4))

    @respx.mock
    async def test_zero_byte_file_is_refetched(self, client, tmp_path):
        mock_plain(2)
        segments = plain_segments(2)
        config = make_config(tmp_path)
        work = tmp_path / "work"
        work.mkdir(parents=True)
        (work / "000000.seg").write_bytes(b"")  # 끊긴 흔적

        await download_segments(
            segments, client=client, config=config, work_dir=work
        )
        assert (work / "000000.seg").read_bytes() == payload(0)


class TestEncryptedSegments:
    @respx.mock
    async def test_aes128_segments_are_decrypted(self, client, tmp_path):
        key = EncryptionKey(method="AES-128", uri=f"{BASE}/key.bin", iv=IV)
        segments = tuple(
            Segment(index=i, url=f"{BASE}/enc{i}.ts", key=key, media_sequence=i)
            for i in range(3)
        )

        respx.get(f"{BASE}/key.bin").mock(
            return_value=httpx.Response(200, content=KEY_BYTES)
        )
        for i in range(3):
            cipher = AES.new(KEY_BYTES, AES.MODE_CBC, IV)
            encrypted = cipher.encrypt(pad(payload(i), AES.block_size))
            respx.get(f"{BASE}/enc{i}.ts").mock(
                return_value=httpx.Response(200, content=encrypted)
            )

        merged = await download_segments(
            segments,
            client=client,
            config=make_config(tmp_path),
            work_dir=tmp_path / "work",
        )

        assert merged.read_bytes() == b"".join(payload(i) for i in range(3))

    @respx.mock
    async def test_key_is_fetched_only_once(self, client, tmp_path):
        key = EncryptionKey(method="AES-128", uri=f"{BASE}/key.bin", iv=IV)
        segments = tuple(
            Segment(index=i, url=f"{BASE}/enc{i}.ts", key=key, media_sequence=i)
            for i in range(5)
        )

        key_route = respx.get(f"{BASE}/key.bin").mock(
            return_value=httpx.Response(200, content=KEY_BYTES)
        )
        for i in range(5):
            cipher = AES.new(KEY_BYTES, AES.MODE_CBC, IV)
            respx.get(f"{BASE}/enc{i}.ts").mock(
                return_value=httpx.Response(
                    200, content=cipher.encrypt(pad(payload(i), AES.block_size))
                )
            )

        await download_segments(
            segments,
            client=client,
            config=make_config(tmp_path),
            work_dir=tmp_path / "work",
        )

        assert key_route.call_count == 1


class TestWorkDir:
    def test_same_stream_yields_same_dir(self, tmp_path):
        segments = plain_segments(3)
        out = tmp_path / "movie.mp4"
        assert work_dir_for(segments, out) == work_dir_for(segments, out)

    def test_different_stream_yields_different_dir(self, tmp_path):
        out = tmp_path / "movie.mp4"
        assert work_dir_for(plain_segments(3), out) != work_dir_for(
            plain_segments(4), out
        )

    def test_empty_raises(self, tmp_path):
        with pytest.raises(DownloadError):
            work_dir_for((), tmp_path / "movie.mp4")

    def test_cleanup_removes_dir(self, tmp_path):
        target = tmp_path / "work"
        target.mkdir()
        (target / "a.seg").write_bytes(b"x")
        cleanup(target)
        assert not target.exists()

    def test_cleanup_is_safe_when_missing(self, tmp_path):
        cleanup(tmp_path / "does-not-exist")
