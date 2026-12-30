"""작업 하나를 실제로 수행하는 코루틴.

UI 는 여기 있는 run_job 을 브리지에 제출하기만 한다.
화질을 사용자에게 물어야 하는 경우에는 ChoiceBroker 를 통해 답을 기다린다.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

from ..config import Config
from ..errors import VdlError
from ..http_client import open_client
from ..pipeline import DownloadRequest, inspect, run_download
from .bridge import AsyncBridge, EventKind
from .jobs import Job, JobState
from .reporter import GuiReporter

ASK_QUALITY = "ask"


class ChoiceBroker:
    """화질 선택을 UI 스레드에서 받아 워커 코루틴에 전달한다.

    워커는 wait() 에서 멈춰 있고, 사용자가 고르면 UI 스레드가 resolve() 를 부른다.
    asyncio Future 는 자기 루프에서만 건드릴 수 있으므로 call_soon_threadsafe 를 쓴다.
    """

    def __init__(self) -> None:
        self._pending: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Future]] = {}

    async def wait(self, job_id: str) -> int:
        """사용자가 화질 번호를 고를 때까지 기다린다."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future[int] = loop.create_future()
        self._pending[job_id] = (loop, future)
        try:
            return await future
        finally:
            self._pending.pop(job_id, None)

    def resolve(self, job_id: str, variant_index: int) -> bool:
        """UI 스레드에서 호출한다. 기다리는 작업이 없으면 False."""
        entry = self._pending.get(job_id)
        if entry is None:
            return False
        loop, future = entry

        def _set() -> None:
            if not future.done():
                future.set_result(variant_index)

        loop.call_soon_threadsafe(_set)
        return True

    def is_waiting(self, job_id: str) -> bool:
        return job_id in self._pending

    def abandon(self, job_id: str) -> None:
        """작업이 취소되면 기다림도 끝낸다."""
        entry = self._pending.pop(job_id, None)
        if entry is None:
            return
        loop, future = entry

        def _cancel() -> None:
            if not future.done():
                future.cancel()

        loop.call_soon_threadsafe(_cancel)


async def run_job(
    job: Job,
    *,
    config: Config,
    bridge: AsyncBridge,
    broker: ChoiceBroker,
) -> None:
    """작업 하나를 끝까지 수행하고 결과를 이벤트로 알린다."""
    reporter = GuiReporter(bridge, job.id)
    request = DownloadRequest(
        url=job.url,
        quality="best" if job.quality == ASK_QUALITY else job.quality,
        language=job.language,
    )

    try:
        bridge.post(job.id, EventKind.STATE, state=JobState.DETECTING)

        async with open_client(config) as client:
            inspection = await inspect(request, client, config, reporter)
            reporter.show_variants(inspection.rows, inspection.info)

            if job.quality == ASK_QUALITY:
                bridge.post(job.id, EventKind.STATE, state=JobState.CHOOSING)
                chosen = await broker.wait(job.id)
                request = replace(request, variant_index=chosen)

            bridge.post(
                job.id,
                EventKind.PROGRESS,
                state=JobState.DOWNLOADING,
                progress=0.0,
                detail="시작",
            )
            output_path = await run_download(
                request, inspection, client, config, reporter
            )

    except asyncio.CancelledError:
        broker.abandon(job.id)
        bridge.post(job.id, EventKind.STATE, state=JobState.CANCELLED)
        raise
    except VdlError as exc:
        broker.abandon(job.id)
        bridge.post(job.id, EventKind.FAILED, message=str(exc))
        return
    except Exception as exc:  # 예상 못 한 오류도 UI 에서 볼 수 있어야 한다
        broker.abandon(job.id)
        bridge.post(
            job.id,
            EventKind.FAILED,
            message=f"예상하지 못한 오류: {type(exc).__name__}: {exc}",
        )
        return

    size = output_path.stat().st_size if output_path.exists() else 0
    bridge.post(
        job.id,
        EventKind.FINISHED,
        path=str(output_path),
        size=size,
    )
