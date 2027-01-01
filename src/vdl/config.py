"""실행 설정과 검증.

설정값은 CLI 인자 > 환경변수 > 기본값 순으로 결정된다.
시스템 경계이므로 여기서 전부 검증한다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

from .errors import ConfigError

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_LIMITS = {
    "concurrency": (1, 64),
    "timeout": (1.0, 600.0),
    "retries": (0, 20),
    "browser_wait": (0.0, 120.0),
    "max_rate": (10_000.0, 10_000_000_000.0),
}


def _env_int(name: str, fallback: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return fallback
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(
            f"환경변수 {name} 의 값 '{raw}' 을(를) 정수로 읽을 수 없습니다."
        ) from exc


def _env_float(name: str, fallback: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return fallback
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(
            f"환경변수 {name} 의 값 '{raw}' 을(를) 숫자로 읽을 수 없습니다."
        ) from exc


def _check_range(name: str, value: float) -> None:
    low, high = _LIMITS[name]
    if not (low <= value <= high):
        raise ConfigError(
            f"{name} 값 {value} 이(가) 허용 범위를 벗어났습니다 ({low} ~ {high})."
        )


@dataclass(frozen=True, slots=True)
class Config:
    """한 번의 실행에 적용되는 모든 설정."""

    output_dir: Path
    concurrency: int = 8
    timeout: float = 30.0
    retries: int = 4
    user_agent: str = DEFAULT_USER_AGENT
    browser_wait: float = 8.0
    headed: bool = False
    keep_temp: bool = False
    ffmpeg_path: str | None = None
    verify_tls: bool = True
    max_rate: float | None = None  # 전체 속도 제한 (바이트/초)
    cookies_file: str | None = None
    use_profile: bool = False  # vdl --login 으로 저장한 로그인 세션 사용

    @classmethod
    def create(
        cls,
        *,
        output_dir: str | Path | None = None,
        concurrency: int | None = None,
        timeout: float | None = None,
        retries: int | None = None,
        user_agent: str | None = None,
        browser_wait: float | None = None,
        headed: bool = False,
        keep_temp: bool = False,
        ffmpeg_path: str | None = None,
        verify_tls: bool = True,
        max_rate: float | None = None,
        cookies_file: str | None = None,
        use_profile: bool = False,
    ) -> "Config":
        """CLI 인자 > 환경변수 > 기본값 순으로 설정을 만들고 검증한다."""
        resolved_out = Path(
            output_dir
            if output_dir is not None
            else os.environ.get("VDL_OUTPUT_DIR") or Path.cwd() / "downloads"
        ).expanduser()

        cfg = cls(
            output_dir=resolved_out,
            concurrency=(
                _env_int("VDL_CONCURRENCY", 8) if concurrency is None else concurrency
            ),
            timeout=(timeout if timeout is not None else _env_float("VDL_TIMEOUT", 30.0)),
            retries=(retries if retries is not None else _env_int("VDL_RETRIES", 4)),
            user_agent=(
                user_agent or os.environ.get("VDL_USER_AGENT") or DEFAULT_USER_AGENT
            ),
            browser_wait=(
                browser_wait
                if browser_wait is not None
                else _env_float("VDL_BROWSER_WAIT", 8.0)
            ),
            headed=headed,
            keep_temp=keep_temp,
            ffmpeg_path=ffmpeg_path or os.environ.get("VDL_FFMPEG_PATH"),
            verify_tls=verify_tls,
            max_rate=max_rate,
            cookies_file=cookies_file,
            use_profile=use_profile,
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        """범위와 경로를 검증한다. 문제가 있으면 ConfigError."""
        _check_range("concurrency", self.concurrency)
        _check_range("timeout", self.timeout)
        _check_range("retries", self.retries)
        _check_range("browser_wait", self.browser_wait)
        if self.max_rate is not None:
            _check_range("max_rate", self.max_rate)
        if self.cookies_file and not Path(self.cookies_file).is_file():
            raise ConfigError(f"쿠키 파일이 없습니다: {self.cookies_file}")

        if not self.user_agent.strip():
            raise ConfigError("user_agent 가 비어 있습니다.")

        if self.ffmpeg_path and not Path(self.ffmpeg_path).exists():
            raise ConfigError(
                f"지정한 ffmpeg 경로가 존재하지 않습니다: {self.ffmpeg_path}",
                hint="--ffmpeg 값을 확인하거나 옵션을 빼고 PATH 자동 탐지를 쓰세요.",
            )

    def ensure_output_dir(self) -> Path:
        """출력 디렉터리를 만들고 쓰기 가능한지 확인한다."""
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ConfigError(
                f"출력 디렉터리를 만들 수 없습니다: {self.output_dir}",
                hint=str(exc),
            ) from exc
        if not os.access(self.output_dir, os.W_OK):
            raise ConfigError(f"출력 디렉터리에 쓸 권한이 없습니다: {self.output_dir}")
        return self.output_dir

    def with_overrides(self, **changes: object) -> "Config":
        """새 Config 를 반환한다 (원본 불변)."""
        updated = replace(self, **changes)  # type: ignore[arg-type]
        updated.validate()
        return updated

    @property
    def base_headers(self) -> dict[str, str]:
        """컨텍스트가 없을 때 쓰는 최소 헤더."""
        return {
            "user-agent": self.user_agent,
            "accept": "*/*",
            "accept-language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
        }
