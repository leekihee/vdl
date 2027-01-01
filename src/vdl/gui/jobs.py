"""다운로드 작업(Job) 모델과 저장소.

GUI 위젯과 무관한 순수 상태 관리다. 화면은 이 상태를 그리기만 한다.
Job 은 불변이며 바뀔 때마다 새 객체로 교체된다.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path

from ..manifest.select import VariantRow

_counter = itertools.count(1)
_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)

# 탐지가 끝난 뒤 사용자에게 화질을 묻는 작업의 quality 값
ASK_QUALITY = "ask"


def extract_urls(text: str) -> tuple[str, ...]:
    """붙여넣은 글에서 주소만 순서대로 뽑는다. 중복은 한 번만."""
    return tuple(dict.fromkeys(_URL_RE.findall(text)))


class JobState(str, Enum):
    """작업의 진행 단계."""

    QUEUED = "queued"
    DETECTING = "detecting"
    CHOOSING = "choosing"
    DOWNLOADING = "downloading"
    RECORDING = "recording"
    MUXING = "muxing"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def label(self) -> str:
        return {
            JobState.QUEUED: "대기",
            JobState.DETECTING: "탐지 중",
            JobState.CHOOSING: "화질 선택 필요",
            JobState.DOWNLOADING: "받는 중",
            JobState.RECORDING: "녹화 중",
            JobState.MUXING: "병합 중",
            JobState.DONE: "완료",
            JobState.FAILED: "실패",
            JobState.CANCELLED: "취소됨",
        }[self]

    @property
    def is_finished(self) -> bool:
        return self in {JobState.DONE, JobState.FAILED, JobState.CANCELLED}

    @property
    def is_active(self) -> bool:
        return self in {
            JobState.DETECTING,
            JobState.DOWNLOADING,
            JobState.RECORDING,
            JobState.MUXING,
        }


@dataclass(frozen=True, slots=True)
class Job:
    """다운로드 작업 하나."""

    id: str
    url: str
    quality: str = "best"
    language: str | None = None
    audio_format: str | None = None
    state: JobState = JobState.QUEUED
    title: str | None = None
    message: str = ""
    progress: float = 0.0
    detail: str = ""
    output_path: Path | None = None
    rows: tuple[VariantRow, ...] = ()
    chosen_index: int | None = None
    sources: tuple[str, ...] = ()
    source_index: int = 1
    log: tuple[str, ...] = field(default_factory=tuple)

    @property
    def display_name(self) -> str:
        return self.title or self.url

    @property
    def progress_text(self) -> str:
        if self.state is JobState.DONE:
            return "100%"
        if not self.state.is_active or self.state is JobState.RECORDING:
            return "-"
        return f"{self.progress * 100:.0f}%"

    @property
    def asks_quality(self) -> bool:
        return self.quality == ASK_QUALITY

    @property
    def can_cancel(self) -> bool:
        return not self.state.is_finished

    @property
    def can_retry(self) -> bool:
        return self.state in {JobState.FAILED, JobState.CANCELLED}


def new_job(
    url: str,
    quality: str = "best",
    language: str | None = None,
    audio_format: str | None = None,
) -> Job:
    """새 작업을 만든다. id 는 실행 중 유일하다."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("주소가 비어 있습니다.")
    return Job(
        id=f"job{next(_counter)}",
        url=cleaned,
        quality=quality,
        language=language,
        audio_format=audio_format,
    )


class JobStore:
    """작업들을 순서대로 보관한다.

    Tk 메인 스레드에서만 건드린다. 워커 스레드는 이벤트만 보낸다.
    """

    def __init__(self) -> None:
        self._order: list[str] = []
        self._jobs: dict[str, Job] = {}

    def __len__(self) -> int:
        return len(self._order)

    def __contains__(self, job_id: object) -> bool:
        return job_id in self._jobs

    def add(self, job: Job) -> Job:
        if job.id in self._jobs:
            raise KeyError(f"이미 있는 작업입니다: {job.id}")
        self._jobs[job.id] = job
        self._order.append(job.id)
        return job

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def all(self) -> tuple[Job, ...]:
        return tuple(self._jobs[i] for i in self._order)

    def update(self, job_id: str, **changes) -> Job | None:
        """작업을 새 값으로 교체한다. 없으면 None."""
        current = self._jobs.get(job_id)
        if current is None:
            return None
        updated = replace(current, **changes)
        self._jobs[job_id] = updated
        return updated

    def append_log(self, job_id: str, line: str, limit: int = 300) -> Job | None:
        """로그 한 줄을 덧붙인다. 오래된 줄은 버린다."""
        current = self._jobs.get(job_id)
        if current is None:
            return None
        combined = (*current.log, line)[-limit:]
        return self.update(job_id, log=combined)

    def remove(self, job_id: str) -> bool:
        if job_id not in self._jobs:
            return False
        del self._jobs[job_id]
        self._order.remove(job_id)
        return True

    def clear_finished(self) -> int:
        """끝난 작업을 목록에서 치운다. 치운 개수를 돌려준다."""
        finished = [i for i in self._order if self._jobs[i].state.is_finished]
        for job_id in finished:
            self.remove(job_id)
        return len(finished)

    def next_runnable(self) -> Job | None:
        """다음에 실행할 대기 작업. 없으면 None."""
        for job_id in self._order:
            if self._jobs[job_id].state is JobState.QUEUED:
                return self._jobs[job_id]
        return None

    def has_active(self) -> bool:
        return self.active_count() > 0

    def active_count(self) -> int:
        return sum(1 for job in self._jobs.values() if job.state.is_active)

    def has_pending(self, url: str, audio_format: str | None) -> bool:
        """같은 것을 아직 받는 중이거나 대기 중인지."""
        return any(
            job.url == url
            and job.audio_format == audio_format
            and not job.state.is_finished
            for job in self._jobs.values()
        )
