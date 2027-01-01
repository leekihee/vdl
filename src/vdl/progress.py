"""콘솔 출력과 진행률 표시.

CLI 가 화면에 무엇을 어떻게 보여줄지는 전부 여기 모아둔다.
파이프라인은 Reporter 인터페이스만 알면 되므로 나중에 GUI 를 붙일 때
이 파일만 갈아끼우면 된다.
"""

from __future__ import annotations

import time
from collections import deque
from contextlib import asynccontextmanager
from typing import AsyncIterator, Callable, Sequence

from rich.console import Console
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.table import Table

from .detect.orchestrator import DetectionResult
from .download.live import LiveProgress
from .download.segments import DownloadProgress
from .manifest.loader import StreamInfo
from .manifest.select import VariantRow


_MB = 1024 * 1024
_SPEED_WINDOW = 8.0
_MIN_SPEED_SPAN = 0.5


def _format_duration(seconds: float | None) -> str:
    if not seconds or seconds <= 0:
        return "알 수 없음"
    total = int(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}시간 {minutes}분 {secs}초"
    if minutes:
        return f"{minutes}분 {secs}초"
    return f"{secs}초"


def format_speed(rate: float | None) -> str:
    if not rate:
        return ""
    if rate >= _MB:
        return f"{rate / _MB:,.1f} MB/s"
    return f"{rate / 1024:,.0f} KB/s"


def format_eta(seconds: float | None) -> str:
    if seconds is None:
        return ""
    minutes, secs = divmod(int(seconds) + 1, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}시간 {minutes}분 남음"
    return f"{minutes}분 {secs}초 남음" if minutes else f"{secs}초 남음"


def describe_live(state: LiveProgress) -> str:
    text = f"{_format_duration(state.seconds)} / {state.downloaded_bytes / _MB:,.1f} MB"
    return f"{text} (놓친 조각 {state.missed}개)" if state.missed else text


class SpeedMeter:
    """최근 몇 초의 기록으로 속도와 남은 시간을 잰다."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._samples: deque[tuple[float, int, float]] = deque()

    def add(self, fresh_bytes: int, ratio: float) -> None:
        """이번 실행에서 받은 누적 바이트와 전체 진행률을 기록한다."""
        now = self._clock()
        if fresh_bytes <= 0:
            # 이어받기로 건너뛴 몫이 속도로 잡히지 않게 한다
            self._samples.clear()
        self._samples.append((now, fresh_bytes, ratio))
        while now - self._samples[0][0] > _SPEED_WINDOW and len(self._samples) > 2:
            self._samples.popleft()

    def _rate(self, column: int) -> float | None:
        if len(self._samples) < 2:
            return None
        first, last = self._samples[0], self._samples[-1]
        elapsed = last[0] - first[0]
        if elapsed < _MIN_SPEED_SPAN:
            return None
        gained = last[column] - first[column]
        return gained / elapsed if gained > 0 else None

    @property
    def bytes_per_second(self) -> float | None:
        return self._rate(1)

    @property
    def seconds_left(self) -> float | None:
        rate = self._rate(2)
        return (1.0 - self._samples[-1][2]) / rate if rate else None


class Reporter:
    """콘솔에 상황을 보여준다."""

    def __init__(self, console: Console | None = None, quiet: bool = False) -> None:
        self.console = console or Console()
        self.quiet = quiet
        self.is_recording = False  # 라이브 녹화 중이면 True

    def info(self, message: str) -> None:
        if not self.quiet:
            self.console.print(message)

    def step(self, message: str) -> None:
        if not self.quiet:
            self.console.print(f"[cyan]>[/cyan] {message}")

    def success(self, message: str) -> None:
        self.console.print(f"[green]완료[/green] {message}")

    def warn(self, message: str) -> None:
        self.console.print(f"[yellow]주의[/yellow] {message}")

    def error(self, message: str) -> None:
        self.console.print(f"[red]오류[/red] {message}")

    def show_sources(self, detection: DetectionResult) -> None:
        """탐지된 소스 목록을 표로 보여준다."""
        route = "정적 분석" if detection.method.value == "static" else "브라우저 탐지"
        self.info("")
        self.info(f"[bold]탐지 경로[/bold]: {route}")
        if detection.title:
            self.info(f"[bold]페이지 제목[/bold]: {detection.title}")

        table = Table(title=f"발견된 스트리밍 소스 {len(detection.sources)}개")
        table.add_column("#", justify="right", style="dim")
        table.add_column("종류")
        table.add_column("주소", overflow="fold")

        for position, source in enumerate(detection.sources, start=1):
            table.add_row(str(position), source.kind.label, source.url)

        self.console.print(table)

    def show_variants(self, rows: Sequence[VariantRow], info: StreamInfo) -> None:
        """화질 목록을 표로 보여준다."""
        table = Table(title="선택 가능한 화질")
        table.add_column("#", justify="right", style="dim")
        table.add_column("해상도", justify="right")
        table.add_column("비트레이트", justify="right")
        table.add_column("FPS", justify="right")
        table.add_column("코덱", overflow="fold")

        for row in rows:
            table.add_row(
                str(row.index), row.resolution, row.bitrate, row.fps, row.codecs
            )

        self.console.print(table)
        self.info(f"재생 시간: {_format_duration(info.duration)}")
        if info.audio_tracks:
            languages = ", ".join(
                t.language or t.name or "?" for t in info.audio_tracks
            )
            self.info(f"오디오 트랙: {len(info.audio_tracks)}개 ({languages})")
        if info.is_live:
            self.info("라이브 스트림입니다.")
        if info.subtitles:
            names = ", ".join(t.label for t in info.subtitles)
            self.info(f"자막: {len(info.subtitles)}개 ({names})")

    @asynccontextmanager
    async def track_segments(
        self, label: str, total: int
    ) -> AsyncIterator[Callable[[DownloadProgress], None]]:
        """세그먼트 다운로드 진행률 막대를 띄운다."""
        if self.quiet:
            yield lambda _: None
            return

        progress = Progress(
            SpinnerColumn(),
            TextColumn("[bold blue]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            TextColumn("{task.completed}/{task.total} 조각"),
            TextColumn("{task.fields[speed]}"),
            TimeRemainingColumn(),
            console=self.console,
        )
        with progress:
            task = progress.add_task(label, total=total, speed="")
            meter = SpeedMeter()

            def update(state: DownloadProgress) -> None:
                meter.add(state.fresh_bytes, state.ratio)
                progress.update(
                    task,
                    completed=state.completed,
                    speed=format_speed(meter.bytes_per_second),
                )

            yield update

    @asynccontextmanager
    async def track_direct(
        self, label: str, total: int
    ) -> AsyncIterator[Callable[[DownloadProgress], None]]:
        """단일 파일 다운로드 진행률 막대를 띄운다."""
        if self.quiet:
            yield lambda _: None
            return

        progress = Progress(
            SpinnerColumn(),
            TextColumn("[bold blue]{task.description}"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=self.console,
        )
        with progress:
            task = progress.add_task(label, total=total or None)

            def update(state: DownloadProgress) -> None:
                progress.update(
                    task,
                    completed=state.downloaded_bytes,
                    total=state.total or None,
                )

            yield update

    @asynccontextmanager
    async def track_live(
        self, limit: float | None
    ) -> AsyncIterator[Callable[[LiveProgress], None]]:
        """라이브 녹화 상황을 띄운다."""
        self._announce_live(limit)
        self.is_recording = True
        try:
            async with self._live_display() as update:
                yield update
        finally:
            self.is_recording = False

    def _announce_live(self, limit: float | None) -> None:
        until = f"{_format_duration(limit)} 동안" if limit else "Ctrl+C 를 누를 때까지"
        self.info(f"라이브 녹화를 시작합니다. {until} 받습니다.")

    @asynccontextmanager
    async def _live_display(self) -> AsyncIterator[Callable[[LiveProgress], None]]:
        if self.quiet:
            yield lambda _: None
            return

        progress = Progress(
            SpinnerColumn(),
            TextColumn("[bold red]녹화 중[/bold red] {task.description}"),
            console=self.console,
        )
        with progress:
            task = progress.add_task("", total=None)

            def update(state: LiveProgress) -> None:
                progress.update(task, description=describe_live(state))

            yield update

    @asynccontextmanager
    async def track_mux(self) -> AsyncIterator[Callable[[float], None]]:
        """ffmpeg 병합 진행률 막대를 띄운다."""
        if self.quiet:
            yield lambda _: None
            return

        progress = Progress(
            SpinnerColumn(),
            TextColumn("[bold magenta]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            console=self.console,
        )
        with progress:
            task = progress.add_task("병합 중", total=100)

            def update(ratio: float) -> None:
                progress.update(task, completed=min(100, int(ratio * 100)))

            yield update
