"""Tk 메인루프와 asyncio 이벤트 루프를 잇는 다리.

Tk 는 자기 스레드에서 while 루프를 돌고, 우리 다운로드 파이프라인은 asyncio 다.
둘은 같은 스레드에서 살 수 없으므로 이벤트 루프를 **별도 스레드**에서 돌리고,
워커가 만든 소식은 스레드 안전 큐에 넣어 Tk 가 주기적으로 꺼내 가게 한다.

우체통과 같다. 워커는 편지를 넣기만 하고, UI 는 정해진 간격으로 확인만 한다.
서로 기다리지 않으므로 화면이 멈추지 않는다.
"""

from __future__ import annotations

import asyncio
import queue
import threading
from concurrent.futures import Future
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Coroutine


class EventKind(str, Enum):
    """워커가 UI 로 보내는 소식의 종류."""

    STATE = "state"
    PROGRESS = "progress"
    LOG = "log"
    SOURCES = "sources"
    VARIANTS = "variants"
    FINISHED = "finished"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class UiEvent:
    """워커 -> UI 로 전달되는 소식 하나."""

    job_id: str
    kind: EventKind
    payload: dict[str, Any] = field(default_factory=dict)


class TaskHandle:
    """실행 중인 작업 하나를 취소할 수 있는 손잡이."""

    def __init__(self, future: Future) -> None:
        self._future = future

    def cancel(self) -> bool:
        """작업을 취소한다. 이미 끝났으면 False."""
        return self._future.cancel()

    @property
    def done(self) -> bool:
        return self._future.done()

    def exception(self) -> BaseException | None:
        if not self._future.done() or self._future.cancelled():
            return None
        return self._future.exception()


class AsyncBridge:
    """백그라운드 asyncio 루프 + UI 이벤트 큐."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._events: queue.Queue[UiEvent] = queue.Queue()

    # ------------------------------------------------------------------
    # 수명 관리
    # ------------------------------------------------------------------

    def start(self) -> None:
        """이벤트 루프 스레드를 띄운다. 이미 떠 있으면 아무것도 하지 않는다."""
        if self._thread is not None and self._thread.is_alive():
            return

        self._ready.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="vdl-async", daemon=True
        )
        self._thread.start()
        # 루프가 실제로 준비될 때까지 기다린다
        if not self._ready.wait(timeout=10.0):
            raise RuntimeError("asyncio 루프를 시작하지 못했습니다.")

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            try:
                _cancel_pending(loop)
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                loop.close()

    def stop(self, timeout: float = 5.0) -> None:
        """루프를 멈추고 스레드가 끝나기를 기다린다."""
        loop, thread = self._loop, self._thread
        if loop is None or thread is None:
            return

        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=timeout)
        self._loop = None
        self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ------------------------------------------------------------------
    # 작업 제출
    # ------------------------------------------------------------------

    def submit(self, coro: Coroutine[Any, Any, Any]) -> TaskHandle:
        """코루틴을 백그라운드 루프에서 실행한다."""
        if self._loop is None:
            coro.close()
            raise RuntimeError("브리지가 아직 시작되지 않았습니다.")
        return TaskHandle(asyncio.run_coroutine_threadsafe(coro, self._loop))

    # ------------------------------------------------------------------
    # 이벤트 전달
    # ------------------------------------------------------------------

    def post(
        self, job_id: str, kind: EventKind, **payload: Any
    ) -> None:
        """워커 스레드에서 UI 로 소식을 보낸다."""
        self._events.put(UiEvent(job_id=job_id, kind=kind, payload=payload))

    def drain(self, limit: int = 200) -> list[UiEvent]:
        """UI 스레드에서 쌓인 소식을 한꺼번에 꺼낸다.

        한 번에 너무 많이 처리하면 화면이 버벅이므로 상한을 둔다.
        """
        collected: list[UiEvent] = []
        for _ in range(limit):
            try:
                collected.append(self._events.get_nowait())
            except queue.Empty:
                break
        return collected

    @property
    def pending_events(self) -> int:
        return self._events.qsize()


def _cancel_pending(loop: asyncio.AbstractEventLoop) -> None:
    """루프를 닫기 전에 남은 작업을 정리한다."""
    pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
    if not pending:
        return
    for task in pending:
        task.cancel()
    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
