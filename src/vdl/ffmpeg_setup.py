"""ffmpeg 실행파일 탐색.

winget 으로 설치하면 PATH 가 수정되지만 이미 열려 있던 셸에는 반영되지 않는다.
그래서 PATH 뿐 아니라 winget 설치 경로까지 직접 뒤진다.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

from .errors import FFmpegError

_INSTALL_HINT = (
    "Windows: winget install --id Gyan.FFmpeg -e --source winget\n"
    "  또는 https://www.gyan.dev/ffmpeg/builds/ 에서 받아 PATH 에 추가하세요."
)


def _winget_candidates() -> list[Path]:
    """winget 이 설치한 ffmpeg 후보 경로들."""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return []

    winget = Path(local) / "Microsoft" / "WinGet"
    candidates: list[Path] = [winget / "Links" / "ffmpeg.exe"]

    packages = winget / "Packages"
    if packages.is_dir():
        for package_dir in packages.glob("Gyan.FFmpeg*"):
            candidates.extend(package_dir.glob("*/bin/ffmpeg.exe"))
            candidates.extend(package_dir.glob("ffmpeg.exe"))

    return candidates


def _common_candidates() -> list[Path]:
    """수동 설치에서 흔한 위치들."""
    paths = [
        Path(r"C:\ffmpeg\bin\ffmpeg.exe"),
        Path(r"C:\Program Files\ffmpeg\bin\ffmpeg.exe"),
        Path("/usr/bin/ffmpeg"),
        Path("/usr/local/bin/ffmpeg"),
        Path("/opt/homebrew/bin/ffmpeg"),
    ]
    return [p for p in paths if p.exists()]


@lru_cache(maxsize=8)
def find_ffmpeg(explicit_path: str | None = None) -> str:
    """ffmpeg 실행파일 경로를 찾는다. 없으면 FFmpegError."""
    if explicit_path:
        candidate = Path(explicit_path)
        if candidate.is_file():
            return str(candidate)
        raise FFmpegError(
            f"지정한 ffmpeg 경로에 파일이 없습니다: {explicit_path}",
            hint="--ffmpeg 값을 확인하세요.",
        )

    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path

    for candidate in (*_winget_candidates(), *_common_candidates()):
        if candidate.is_file():
            return str(candidate)

    raise FFmpegError("ffmpeg 을 찾을 수 없습니다.", hint=_INSTALL_HINT)


def ffmpeg_version(path: str) -> str:
    """ffmpeg 버전 문자열을 돌려준다. 실행 검증도 겸한다."""
    try:
        completed = subprocess.run(
            [path, "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise FFmpegError(f"ffmpeg 실행에 실패했습니다: {path}", hint=str(exc)) from exc

    if completed.returncode != 0:
        raise FFmpegError(
            f"ffmpeg 이 오류를 냈습니다 (종료코드 {completed.returncode}).",
            hint=(completed.stderr or "").strip()[:200],
        )

    first_line = (completed.stdout or "").splitlines()[0] if completed.stdout else ""
    return first_line.strip() or "ffmpeg (버전 정보 없음)"
