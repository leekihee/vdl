"""콘솔 출력과 진행률 표시.

CLI 가 화면에 무엇을 어떻게 보여줄지는 전부 여기 모아둔다.
파이프라인은 Reporter 인터페이스만 알면 되므로 나중에 GUI 를 붙일 때
이 파일만 갈아끼우면 된다.
"""

from __future__ import annotations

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
from .download.segments import DownloadProgress
from .manifest.loader import StreamInfo
from .manifest.select import VariantRow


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


class Reporter:
    """콘솔에 상황을 보여준다."""

    def __init__(self, console: Console | None = None, quiet: bool = False) -> None:
        self.console = console or Console()
        self.quiet = quiet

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
            self.warn("라이브 스트림입니다. 현재 시점까지만 받습니다.")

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
            TimeRemainingColumn(),
            console=self.console,
        )
        with progress:
            task = progress.add_task(label, total=total)

            def update(state: DownloadProgress) -> None:
                progress.update(task, completed=state.completed)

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
