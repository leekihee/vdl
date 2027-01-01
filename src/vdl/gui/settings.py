"""GUI 설정값과 파일 저장.

설정과 끝나지 않은 작업을 사용자 폴더의 gui.json 에 남겨, 창을 닫았다 열어도
그대로 이어지게 한다.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any, Iterable

from ..config import Config
from ..errors import ConfigError
from ..paths import data_dir
from ..pipeline import SUBTITLE_MODES, DownloadRequest
from .jobs import Job, JobState, new_job

_FILE_NAME = "gui.json"
_MB = 1024 * 1024
MAX_PARALLEL = 5


@dataclass(frozen=True, slots=True)
class Settings:
    """GUI 가 들고 있는 설정. Config 와 DownloadRequest 로 변환해 넘긴다."""

    output_dir: Path
    concurrency: int = 8
    retries: int = 4
    timeout: float = 30.0
    browser_wait: float = 8.0
    headed: bool = False
    keep_temp: bool = False
    container: str = ".mp4"
    parallel: int = 1
    limit_mb: float = 0.0  # 초당 MB, 0 이면 제한 없음
    live_minutes: float = 0.0  # 0 이면 방송이 끝나거나 중지할 때까지
    subtitles: str = "none"
    subtitle_languages: str = ""
    use_login: bool = False
    cookies_file: str = ""

    @classmethod
    def default(cls) -> "Settings":
        return cls(output_dir=Path.cwd() / "downloads")

    def with_login(self) -> "Settings":
        return replace(self, use_login=True)

    def validate(self) -> None:
        if not 1 <= self.parallel <= MAX_PARALLEL:
            raise ConfigError(f"동시 작업 수는 1 ~ {MAX_PARALLEL} 이어야 합니다.")
        if self.limit_mb < 0 or self.live_minutes < 0:
            raise ConfigError("속도 제한과 녹화 시간은 0 이상이어야 합니다.")
        if self.container not in {".mp4", ".mkv"} or self.subtitles not in SUBTITLE_MODES:
            raise ConfigError("저장 형식 또는 자막 설정이 올바르지 않습니다.")
        self.to_config()

    def to_config(self) -> Config:
        """검증까지 마친 Config 를 만든다."""
        return Config.create(
            output_dir=self.output_dir,
            concurrency=self.concurrency,
            retries=self.retries,
            timeout=self.timeout,
            browser_wait=self.browser_wait,
            headed=self.headed,
            keep_temp=self.keep_temp,
            max_rate=self.limit_mb * _MB if self.limit_mb else None,
            cookies_file=self.cookies_file or None,
            use_profile=self.use_login,
        )

    def to_request(self, job: Job) -> DownloadRequest:
        languages = tuple(
            x.strip() for x in self.subtitle_languages.split(",") if x.strip()
        )
        return DownloadRequest(
            url=job.url,
            quality="best" if job.asks_quality else job.quality,
            language=job.language,
            container=self.container,
            audio_format=job.audio_format,
            subtitles=self.subtitles,
            subtitle_languages=languages,
            live_seconds=self.live_minutes * 60 if self.live_minutes else None,
        )


def _state_file() -> Path:
    return data_dir() / _FILE_NAME


def save_state(settings: Settings, jobs: Iterable[Job]) -> None:
    """설정과 끝나지 않은 작업을 저장한다."""
    payload = {
        "settings": {**asdict(settings), "output_dir": str(settings.output_dir)},
        "jobs": [
            {
                "url": job.url,
                "quality": job.quality,
                "language": job.language,
                "audio_format": job.audio_format,
                "title": job.title,
                "stopped": job.can_retry,
            }
            for job in jobs
            if job.state is not JobState.DONE
        ],
    }
    path = _state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix(".tmp")
    staging.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    staging.replace(path)


def load_state() -> tuple[Settings, tuple[Job, ...]]:
    """저장된 상태를 읽는다. 파일이 없으면 기본값, 망가졌으면 ConfigError."""
    path = _state_file()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings.default(), ()
    except (OSError, ValueError) as exc:
        raise ConfigError(f"저장된 설정을 읽을 수 없습니다: {path}", hint=str(exc)) from exc

    try:
        return _read_settings(payload["settings"]), tuple(
            _read_job(raw) for raw in payload["jobs"]
        )
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ConfigError(f"저장된 설정의 내용이 올바르지 않습니다: {path}") from exc


def _read_settings(raw: dict[str, Any]) -> Settings:
    known = {f.name for f in fields(Settings)}
    values = {k: v for k, v in raw.items() if k in known}
    settings = Settings(**{**values, "output_dir": Path(values["output_dir"])})
    # 그 사이 쿠키 파일이 없어졌다고 나머지 설정까지 버리지 않는다
    if settings.cookies_file and not Path(settings.cookies_file).is_file():
        settings = replace(settings, cookies_file="")
    settings.validate()
    return settings


def _read_job(raw: dict[str, Any]) -> Job:
    job = new_job(
        raw["url"], raw["quality"], raw.get("language"), raw.get("audio_format")
    )
    stopped = bool(raw.get("stopped"))
    return replace(
        job,
        title=raw.get("title"),
        state=JobState.CANCELLED if stopped else JobState.QUEUED,
        detail="지난번에 멈춘 작업" if stopped else "지난번에 남은 작업",
    )
