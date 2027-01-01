"""작업 하나를 실제로 수행하는 코루틴.

UI 는 여기 있는 run_job 을 브리지에 제출하기만 한다.
화질을 사용자에게 물어야 하는 경우에는 ChoiceBroker 를 통해 답을 기다린다.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

import httpx

from ..config import Config
from ..errors import VdlError
from ..http_client import open_client
from ..pipeline import (
    DownloadRequest,
    Inspection,
    inspect,
    inspect_source,
    run_download,
)
from .bridge import AsyncBridge, EventKind
from .jobs import JobState
from .reporter import GuiReporter


class ChoiceKind(str, Enum):
    VARIANT = "variant"
    SOURCE = "source"


@dataclass(frozen=True, slots=True)
class Choice:
    """사용자가 화면에서 고른 것."""

    kind: ChoiceKind
    index: int


class ChoiceBroker:
    """화질 선택을 UI 스레드에서 받아 워커 코루틴에 전달한다.

    워커는 wait() 에서 멈춰 있고, 사용자가 고르면 UI 스레드가 resolve() 를 부른다.
    asyncio Future 는 자기 루프에서만 건드릴 수 있으므로 call_soon_threadsafe 를 쓴다.
    """

    def __init__(self) -> None:
        self._pending: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Future]] = {}

    async def wait(self, job_id: str) -> Choice:
        """사용자가 고를 때까지 기다린다."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Choice] = loop.create_future()
        self._pending[job_id] = (loop, future)
        try:
            return await future
        finally:
            self._pending.pop(job_id, None)

    def resolve(self, job_id: str, choice: Choice) -> bool:
        """UI 스레드에서 호출한다. 기다리는 작업이 없으면 False."""
        entry = self._pending.get(job_id)
        if entry is None:
            return False
        loop, future = entry

        def _set() -> None:
            if not future.done():
                future.set_result(choice)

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


class StopSwitch:
    """라이브 녹화를 '멈추고 저장' 하라는 신호를 워커에 전달한다."""

    def __init__(self) -> None:
        self._events: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Event]] = {}

    def register(self, job_id: str) -> asyncio.Event:
        event = asyncio.Event()
        self._events[job_id] = (asyncio.get_running_loop(), event)
        return event

    def release(self, job_id: str) -> None:
        self._events.pop(job_id, None)

    def press(self, job_id: str) -> bool:
        """UI 스레드에서 호출한다. 실행 중인 작업이 아니면 False."""
        entry = self._events.get(job_id)
        if entry is None:
            return False
        loop, event = entry
        loop.call_soon_threadsafe(event.set)
        return True


@dataclass(frozen=True, slots=True)
class Workspace:
    """작업을 실행하는 데 필요한 공용 도구."""

    bridge: AsyncBridge
    broker: ChoiceBroker
    stops: StopSwitch


async def run_job(
    run_id: str, request: DownloadRequest, ask: bool, config: Config, tools: Workspace
) -> None:
    """작업 하나를 끝까지 수행하고 결과를 이벤트로 알린다."""
    bridge = tools.bridge
    try:
        path = await _perform(run_id, request, ask, config, tools)
    except asyncio.CancelledError:
        bridge.post(run_id, EventKind.STATE, state=JobState.CANCELLED)
        raise
    except VdlError as exc:
        bridge.post(run_id, EventKind.FAILED, message=str(exc))
    except Exception as exc:  # 예상 못 한 오류도 UI 에서 볼 수 있어야 한다
        bridge.post(
            run_id,
            EventKind.FAILED,
            message=f"예상하지 못한 오류: {type(exc).__name__}: {exc}",
        )
    else:
        size = path.stat().st_size if path.exists() else 0
        bridge.post(run_id, EventKind.FINISHED, path=str(path), size=size)
    finally:
        tools.broker.abandon(run_id)
        tools.stops.release(run_id)


async def _perform(
    run_id: str, request: DownloadRequest, ask: bool, config: Config, tools: Workspace
) -> Path:
    reporter = GuiReporter(tools.bridge, run_id)
    stop = tools.stops.register(run_id)
    tools.bridge.post(run_id, EventKind.STATE, state=JobState.DETECTING)

    async with open_client(config) as client:
        inspection = await inspect(request, client, config, reporter)
        reporter.show_variants(inspection.rows, inspection.info)
        if ask and (inspection.rows or len(inspection.detection.sources) > 1):
            inspection, index = await _ask(
                run_id, inspection, client, config, reporter, tools
            )
            request = replace(request, variant_index=index)

        tools.bridge.post(
            run_id,
            EventKind.PROGRESS,
            state=JobState.DOWNLOADING,
            progress=0.0,
            detail="시작",
        )
        return await run_download(request, inspection, client, config, reporter, stop)


async def _ask(
    run_id: str,
    inspection: Inspection,
    client: httpx.AsyncClient,
    config: Config,
    reporter: GuiReporter,
    tools: Workspace,
) -> tuple[Inspection, int]:
    """화질을 고를 때까지 기다린다. 그 사이 다른 소스로 바꿔볼 수 있다."""
    while True:
        tools.bridge.post(
            run_id, EventKind.STATE, state=JobState.CHOOSING, message="화질을 고르세요"
        )
        choice = await tools.broker.wait(run_id)
        if choice.kind is ChoiceKind.VARIANT:
            return inspection, choice.index

        tools.bridge.post(run_id, EventKind.STATE, state=JobState.DETECTING)
        try:
            inspection = await inspect_source(
                inspection.detection, choice.index, client, config, reporter
            )
        except VdlError as exc:
            reporter.error(f"이 소스는 열 수 없습니다. {exc}")
            tools.bridge.post(run_id, EventKind.VARIANTS, rows=())
            continue
        reporter.show_variants(inspection.rows, inspection.info)
