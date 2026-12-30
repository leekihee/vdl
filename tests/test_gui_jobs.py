"""작업 큐 상태 관리 테스트 (위젯 없이 순수 로직만)."""

from __future__ import annotations

from pathlib import Path

import pytest

from vdl.gui.jobs import Job, JobState, JobStore, new_job


class TestJobState:
    def test_finished_states(self):
        assert JobState.DONE.is_finished
        assert JobState.FAILED.is_finished
        assert JobState.CANCELLED.is_finished

    def test_unfinished_states(self):
        assert not JobState.QUEUED.is_finished
        assert not JobState.DOWNLOADING.is_finished
        assert not JobState.CHOOSING.is_finished

    def test_active_states(self):
        assert JobState.DETECTING.is_active
        assert JobState.DOWNLOADING.is_active
        assert JobState.MUXING.is_active

    def test_queued_is_not_active(self):
        assert not JobState.QUEUED.is_active

    def test_choosing_is_not_active(self):
        # 사용자를 기다리는 중이므로 실행 중은 아니다
        assert not JobState.CHOOSING.is_active

    def test_every_state_has_korean_label(self):
        for state in JobState:
            assert state.label
            assert state.label != state.value


class TestNewJob:
    def test_creates_queued_job(self):
        job = new_job("https://a.com/x")
        assert job.state is JobState.QUEUED
        assert job.url == "https://a.com/x"

    def test_strips_whitespace(self):
        assert new_job("  https://a.com/x  ").url == "https://a.com/x"

    def test_ids_are_unique(self):
        ids = {new_job("https://a.com/x").id for _ in range(20)}
        assert len(ids) == 20

    def test_empty_url_raises(self):
        with pytest.raises(ValueError):
            new_job("   ")


class TestJobDisplay:
    def test_display_name_prefers_title(self):
        job = new_job("https://a.com/x")
        assert job.display_name == "https://a.com/x"
        titled = Job(**{**_as_dict(job), "title": "강의 3강"})
        assert titled.display_name == "강의 3강"

    def test_progress_text_when_active(self):
        job = Job(id="j", url="u", state=JobState.DOWNLOADING, progress=0.456)
        assert job.progress_text == "46%"

    def test_progress_text_when_done(self):
        job = Job(id="j", url="u", state=JobState.DONE, progress=0.9)
        assert job.progress_text == "100%"

    def test_progress_text_when_queued(self):
        assert Job(id="j", url="u").progress_text == "-"

    def test_can_cancel_only_while_unfinished(self):
        assert Job(id="j", url="u").can_cancel
        assert not Job(id="j", url="u", state=JobState.DONE).can_cancel

    def test_can_retry_only_after_failure(self):
        assert Job(id="j", url="u", state=JobState.FAILED).can_retry
        assert Job(id="j", url="u", state=JobState.CANCELLED).can_retry
        assert not Job(id="j", url="u", state=JobState.DONE).can_retry


def _as_dict(job: Job) -> dict:
    return {f: getattr(job, f) for f in Job.__slots__}


class TestJobStore:
    def test_add_and_get(self):
        store = JobStore()
        job = store.add(new_job("https://a.com/1"))
        assert store.get(job.id) is job
        assert len(store) == 1

    def test_duplicate_id_raises(self):
        store = JobStore()
        job = store.add(new_job("https://a.com/1"))
        with pytest.raises(KeyError):
            store.add(job)

    def test_order_is_insertion_order(self):
        store = JobStore()
        for i in range(3):
            store.add(new_job(f"https://a.com/{i}"))
        assert [j.url for j in store.all()] == [
            "https://a.com/0",
            "https://a.com/1",
            "https://a.com/2",
        ]

    def test_update_replaces_immutably(self):
        store = JobStore()
        job = store.add(new_job("https://a.com/1"))
        updated = store.update(job.id, state=JobState.DOWNLOADING, progress=0.5)
        assert updated is not job
        assert job.state is JobState.QUEUED  # 원본은 그대로
        assert store.get(job.id).state is JobState.DOWNLOADING

    def test_update_missing_returns_none(self):
        assert JobStore().update("nope", progress=1.0) is None

    def test_append_log(self):
        store = JobStore()
        job = store.add(new_job("https://a.com/1"))
        store.append_log(job.id, "첫 줄")
        store.append_log(job.id, "둘째 줄")
        assert store.get(job.id).log == ("첫 줄", "둘째 줄")

    def test_log_is_capped(self):
        store = JobStore()
        job = store.add(new_job("https://a.com/1"))
        for i in range(10):
            store.append_log(job.id, f"줄{i}", limit=4)
        log = store.get(job.id).log
        assert len(log) == 4
        assert log[-1] == "줄9"

    def test_remove(self):
        store = JobStore()
        job = store.add(new_job("https://a.com/1"))
        assert store.remove(job.id) is True
        assert len(store) == 0
        assert store.remove(job.id) is False

    def test_next_runnable_picks_first_queued(self):
        store = JobStore()
        first = store.add(new_job("https://a.com/1"))
        second = store.add(new_job("https://a.com/2"))
        store.update(first.id, state=JobState.DONE)
        assert store.next_runnable().id == second.id

    def test_next_runnable_none_when_all_busy(self):
        store = JobStore()
        job = store.add(new_job("https://a.com/1"))
        store.update(job.id, state=JobState.DOWNLOADING)
        assert store.next_runnable() is None

    def test_has_active(self):
        store = JobStore()
        job = store.add(new_job("https://a.com/1"))
        assert store.has_active() is False
        store.update(job.id, state=JobState.MUXING)
        assert store.has_active() is True

    def test_clear_finished_keeps_running(self):
        store = JobStore()
        done = store.add(new_job("https://a.com/1"))
        running = store.add(new_job("https://a.com/2"))
        failed = store.add(new_job("https://a.com/3"))
        store.update(done.id, state=JobState.DONE, output_path=Path("a.mp4"))
        store.update(running.id, state=JobState.DOWNLOADING)
        store.update(failed.id, state=JobState.FAILED)

        removed = store.clear_finished()

        assert removed == 2
        assert [j.id for j in store.all()] == [running.id]
