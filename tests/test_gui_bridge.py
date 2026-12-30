"""Tk/asyncio 브리지 테스트."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from vdl.gui.bridge import AsyncBridge, EventKind, UiEvent


@pytest.fixture
def bridge():
    b = AsyncBridge()
    b.start()
    yield b
    b.stop()


class TestLifecycle:
    def test_starts_and_reports_running(self, bridge):
        assert bridge.running is True

    def test_start_is_idempotent(self, bridge):
        bridge.start()
        assert bridge.running is True

    def test_stop_ends_thread(self):
        b = AsyncBridge()
        b.start()
        assert b.running is True
        b.stop()
        assert b.running is False

    def test_stop_without_start_is_safe(self):
        AsyncBridge().stop()

    def test_submit_before_start_raises(self):
        b = AsyncBridge()

        async def noop():
            return 1

        with pytest.raises(RuntimeError):
            b.submit(noop())

    def test_loop_runs_in_separate_thread(self, bridge):
        async def which_thread():
            return threading.current_thread().name

        handle = bridge.submit(which_thread())
        # 결과를 읽기 위해 내부 future 에 접근
        name = handle._future.result(timeout=5)
        assert name != threading.current_thread().name
        assert name == "vdl-async"


class TestSubmit:
    def test_coroutine_result(self, bridge):
        async def add():
            await asyncio.sleep(0)
            return 2 + 3

        assert bridge.submit(add())._future.result(timeout=5) == 5

    def test_exception_is_captured(self, bridge):
        async def boom():
            raise ValueError("터짐")

        handle = bridge.submit(boom())
        with pytest.raises(ValueError):
            handle._future.result(timeout=5)
        assert isinstance(handle.exception(), ValueError)

    def test_done_flag(self, bridge):
        async def quick():
            return None

        handle = bridge.submit(quick())
        handle._future.result(timeout=5)
        assert handle.done is True

    def test_cancel_stops_running_coroutine(self, bridge):
        started = threading.Event()
        finished = threading.Event()

        async def slow():
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                finished.set()
                raise

        handle = bridge.submit(slow())
        assert started.wait(timeout=5)
        handle.cancel()
        assert finished.wait(timeout=5)

    def test_exception_none_while_pending(self, bridge):
        async def slow():
            await asyncio.sleep(5)

        handle = bridge.submit(slow())
        assert handle.exception() is None
        handle.cancel()


class TestEvents:
    def test_post_then_drain(self, bridge):
        bridge.post("job1", EventKind.LOG, line="안녕")
        events = bridge.drain()
        assert len(events) == 1
        assert events[0] == UiEvent("job1", EventKind.LOG, {"line": "안녕"})

    def test_drain_on_empty_returns_empty(self, bridge):
        assert bridge.drain() == []

    def test_drain_preserves_order(self, bridge):
        for i in range(5):
            bridge.post("job1", EventKind.PROGRESS, value=i)
        values = [e.payload["value"] for e in bridge.drain()]
        assert values == [0, 1, 2, 3, 4]

    def test_drain_respects_limit(self, bridge):
        for i in range(10):
            bridge.post("job1", EventKind.PROGRESS, value=i)
        assert len(bridge.drain(limit=4)) == 4
        assert bridge.pending_events == 6

    def test_post_from_worker_thread_reaches_ui(self, bridge):
        async def worker():
            bridge.post("job9", EventKind.STATE, state="downloading")

        bridge.submit(worker())._future.result(timeout=5)
        events = bridge.drain()
        assert events[0].job_id == "job9"
        assert events[0].payload["state"] == "downloading"

    def test_many_events_survive_concurrency(self, bridge):
        async def spam(tag: str):
            for i in range(50):
                bridge.post(tag, EventKind.PROGRESS, value=i)
                await asyncio.sleep(0)

        handles = [bridge.submit(spam(f"job{n}")) for n in range(4)]
        for h in handles:
            h._future.result(timeout=10)

        total = 0
        deadline = time.time() + 5
        while total < 200 and time.time() < deadline:
            total += len(bridge.drain(limit=1000))
        assert total == 200
