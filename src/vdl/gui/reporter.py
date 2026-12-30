"""파이프라인이 쓰는 Reporter 의 GUI 구현.

CLI 의 Reporter 는 콘솔에 글자를 찍지만, 이쪽은 같은 호출을 이벤트로 바꿔
브리지 큐에 넣는다. 파이프라인 코드는 둘의 차이를 모른다.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator, Callable, Sequence

from ..detect.orchestrator import DetectionResult
from ..download.segments import DownloadProgress
from ..manifest.loader import StreamInfo
from ..manifest.select import VariantRow
from ..progress import Reporter
from .bridge import AsyncBridge, EventKind
from .jobs import JobState

# 진행률 이벤트를 너무 자주 보내면 UI 큐가 넘친다. 이 간격 이상 변할 때만 보낸다.
_PROGRESS_STEP = 0.005


class GuiReporter(Reporter):
    """Reporter 인터페이스를 이벤트 발행으로 구현한다."""

    def __init__(self, bridge: AsyncBridge, job_id: str) -> None:
        # 부모의 rich Console 은 쓰지 않지만 인터페이스 호환을 위해 초기화한다
        super().__init__(quiet=True)
        self._bridge = bridge
        self._job_id = job_id

    # ------------------------------------------------------------------
    # 메시지
    # ------------------------------------------------------------------

    def _log(self, line: str) -> None:
        self._bridge.post(self._job_id, EventKind.LOG, line=line)

    def info(self, message: str) -> None:
        self._log(message)

    def step(self, message: str) -> None:
        self._log(message)
        self._bridge.post(self._job_id, EventKind.STATE, message=message)

    def success(self, message: str) -> None:
        self._log(f"완료: {message}")

    def warn(self, message: str) -> None:
        self._log(f"주의: {message}")

    def error(self, message: str) -> None:
        self._log(f"오류: {message}")

    # ------------------------------------------------------------------
    # 표 형태 정보
    # ------------------------------------------------------------------

    def show_sources(self, detection: DetectionResult) -> None:
        route = "정적 분석" if detection.method.value == "static" else "브라우저 탐지"
        self._log(f"{route}으로 소스 {len(detection.sources)}개를 찾았습니다.")
        for position, source in enumerate(detection.sources, start=1):
            self._log(f"  {position}. [{source.kind.label}] {source.url}")
        if detection.title:
            self._bridge.post(
                self._job_id, EventKind.STATE, title=detection.title
            )

    def show_variants(
        self, rows: Sequence[VariantRow], info: StreamInfo
    ) -> None:
        self._bridge.post(
            self._job_id,
            EventKind.VARIANTS,
            rows=tuple(rows),
            duration=info.duration,
            is_live=info.is_live,
            audio_count=len(info.audio_tracks),
        )
        for row in rows:
            self._log(f"  {row.index}. {row.resolution} / {row.bitrate} / {row.codecs}")

    # ------------------------------------------------------------------
    # 진행률
    # ------------------------------------------------------------------

    def _progress_pusher(
        self, state: JobState, label: str, use_bytes: bool = False
    ) -> Callable[[DownloadProgress], None]:
        """진행률 콜백을 만든다. 변화가 작으면 이벤트를 건너뛴다."""
        last = {"ratio": -1.0}

        def update(progress: DownloadProgress) -> None:
            if use_bytes:
                total = progress.total or 0
                ratio = progress.downloaded_bytes / total if total else 0.0
                detail = _format_bytes(progress.downloaded_bytes, total)
            else:
                ratio = progress.ratio
                detail = f"{progress.completed}/{progress.total} 조각"

            if ratio - last["ratio"] < _PROGRESS_STEP and ratio < 1.0:
                return
            last["ratio"] = ratio

            self._bridge.post(
                self._job_id,
                EventKind.PROGRESS,
                state=state,
                progress=ratio,
                detail=f"{label} {detail}",
            )

        return update

    @asynccontextmanager
    async def track_segments(
        self, label: str, total: int
    ) -> AsyncIterator[Callable[[DownloadProgress], None]]:
        self._log(f"{label} 세그먼트 {total}개를 받습니다.")
        yield self._progress_pusher(JobState.DOWNLOADING, label)

    @asynccontextmanager
    async def track_direct(
        self, label: str, total: int
    ) -> AsyncIterator[Callable[[DownloadProgress], None]]:
        self._log(f"파일을 직접 받습니다: {label}")
        yield self._progress_pusher(JobState.DOWNLOADING, "파일", use_bytes=True)

    @asynccontextmanager
    async def track_mux(self) -> AsyncIterator[Callable[[float], None]]:
        self._log("ffmpeg 으로 병합합니다.")
        self._bridge.post(
            self._job_id,
            EventKind.PROGRESS,
            state=JobState.MUXING,
            progress=0.0,
            detail="병합 준비 중",
        )
        last = {"ratio": -1.0}

        def update(ratio: float) -> None:
            if ratio - last["ratio"] < 0.01 and ratio < 1.0:
                return
            last["ratio"] = ratio
            self._bridge.post(
                self._job_id,
                EventKind.PROGRESS,
                state=JobState.MUXING,
                progress=ratio,
                detail=f"병합 {ratio * 100:.0f}%",
            )

        yield update


def _format_bytes(done: int, total: int) -> str:
    """'12.3 / 45.6 MB' 형태로 만든다."""
    mb = 1024 * 1024
    if total:
        return f"{done / mb:,.1f} / {total / mb:,.1f} MB"
    return f"{done / mb:,.1f} MB"
