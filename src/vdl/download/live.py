"""HLS 라이브 녹화.

라이브 플레이리스트는 최근 조각 몇 개만 담은 창문과 같다. 창문이 움직이기
전에 주기적으로 들여다보고, 새로 나타난 조각만 순서대로 받아둔다.

방송이 끝나거나, 정한 시간이 되거나, 사용자가 중지하면 그때까지 받은 것을
정상적인 파일로 만든다.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

import httpx

from ..config import Config
from ..errors import DownloadError, VdlError
from ..http_client import request_text
from ..manifest.hls import MediaPlaylistResult, parse_media_playlist
from ..models import RequestContext, Segment
from .decrypt import KeyCache
from .segments import fetch_piece, join_parts, piece_path

# 도중에 합류하면 방송 맨 끝에서 이만큼 앞부터 받는다 (RFC 8216 §6.3.3)
_JOIN_BEHIND = 3
_MIN_POLL = 0.5
_MIN_STALL = 30.0


@dataclass(frozen=True, slots=True)
class LiveProgress:
    """녹화 상황 한 장면."""

    seconds: float
    downloaded_bytes: int
    missed: int


@dataclass(frozen=True, slots=True)
class Recording:
    """녹화 결과."""

    parts: tuple[Path, ...]
    seconds: float
    missed: int


LiveCallback = Callable[[LiveProgress], None]


class LiveRecorder:
    """미디어 플레이리스트 하나를 끝날 때까지 따라간다."""

    def __init__(
        self,
        url: str,
        *,
        client: httpx.AsyncClient,
        config: Config,
        context: RequestContext,
        work_dir: Path,
        stop: asyncio.Event,
        limit: float | None = None,
        on_progress: LiveCallback | None = None,
    ) -> None:
        self._url = url
        self._client = client
        self._config = config
        self._context = context
        self._work_dir = work_dir
        self._stop = stop
        self._limit = limit
        self._on_progress = on_progress
        self._keys = KeyCache(client, config)
        self._gate = asyncio.Semaphore(config.concurrency)
        self._last_sequence: int | None = None
        self._last_init: tuple | None = None
        self._saved: list[Segment] = []
        self._next_index = 0
        self._seconds = 0.0
        self._bytes = 0
        self._missed = 0

    async def run(self) -> Recording:
        """녹화한다. 한 조각도 못 받았으면 DownloadError."""
        self._work_dir.mkdir(parents=True, exist_ok=True)
        last_news = time.monotonic()
        while True:
            playlist = await self._load()
            if playlist is not None:
                fresh = self._new_segments(playlist)
                if fresh:
                    last_news = time.monotonic()
                    await self._save_all(fresh)
                if not playlist.is_live:
                    break
            target = playlist.target_duration if playlist else 0.0
            if self._reached_limit() or self._stop.is_set():
                break
            if time.monotonic() - last_news > max(_MIN_STALL, target * 6):
                break  # 끝났다는 표시 없이 멈춘 방송
            await self._wait(max(_MIN_POLL, target / 2))

        if not any(not s.is_init for s in self._saved):
            raise DownloadError(
                "라이브 스트림에서 받은 영상이 없습니다.",
                hint="방송이 아직 시작되지 않았거나 이미 끝났을 수 있습니다.",
            )
        parts = await asyncio.to_thread(join_parts, self._saved, self._work_dir)
        return Recording(parts, self._seconds, self._missed)

    async def _load(self) -> MediaPlaylistResult | None:
        """플레이리스트를 읽는다. 녹화가 시작된 뒤의 일시적 실패는 넘긴다."""
        try:
            text = await request_text(
                self._client, self._url, config=self._config, context=self._context
            )
            return parse_media_playlist(text, self._url)
        except VdlError:
            if not self._saved:
                raise
            return None

    async def _wait(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    def _reached_limit(self) -> bool:
        return self._limit is not None and self._seconds >= self._limit

    def _new_segments(self, playlist: MediaPlaylistResult) -> list[Segment]:
        """아직 받지 않은 조각을 고르고 저장 번호를 매긴다."""
        media = [s for s in playlist.segments if not s.is_init]
        newest = media[-1].media_sequence or 0
        if self._last_sequence is None:
            whole = playlist.from_start or not playlist.is_live
            first = 0 if whole else max(0, len(media) - _JOIN_BEHIND)
            self._last_sequence = (media[first].media_sequence or 0) - 1
        elif newest < self._last_sequence - len(media) - 10:
            # 송출기가 재시작해 번호가 처음으로 돌아갔다
            self._last_sequence = (media[0].media_sequence or 0) - 1

        fresh: list[Segment] = []
        init: Segment | None = None
        for segment in playlist.segments:
            if segment.is_init:
                init = segment
                continue
            if (segment.media_sequence or 0) <= self._last_sequence:
                continue
            if self._reached_limit():
                break
            if init is not None and (init.url, init.byte_range) != self._last_init:
                self._last_init = (init.url, init.byte_range)
                fresh.append(self._numbered(init))
            fresh.append(self._numbered(segment))
            self._last_sequence = segment.media_sequence or 0
            self._seconds += segment.duration
        return fresh

    def _numbered(self, segment: Segment) -> Segment:
        numbered = replace(segment, index=self._next_index)
        self._next_index += 1
        return numbered

    async def _save_all(self, segments: list[Segment]) -> None:
        results = await asyncio.gather(*(self._save(s) for s in segments))
        self._saved.extend(s for s, ok in zip(segments, results) if ok)

    async def _save(self, segment: Segment) -> bool:
        """조각 하나를 받는다. 이미 창문을 벗어난 조각은 건너뛴다."""
        async with self._gate:
            try:
                await fetch_piece(
                    segment,
                    client=self._client,
                    config=self._config,
                    context=self._context,
                    keys=self._keys,
                    target=piece_path(self._work_dir, segment.index),
                    on_bytes=self._count,
                )
                return True
            except DownloadError:
                if segment.is_init:
                    raise  # 초기화 조각 없이는 뒤가 전부 재생되지 않는다
                self._missed += 1
                self._seconds -= segment.duration
                return False

    def _count(self, delta: int) -> None:
        self._bytes += delta
        if self._on_progress:
            self._on_progress(LiveProgress(self._seconds, self._bytes, self._missed))
