"""ffmpeg 병합(mux).

받아온 조각들은 TS 나 fMP4 스트림이라 그대로는 일반 플레이어에서
탐색(seek)이 안 되는 경우가 많다. 재인코딩 없이 컨테이너만 mp4 로 바꾼다.
재인코딩이 아니라 포장지만 바꾸는 작업이라 빠르고 화질 손실도 없다.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..errors import FFmpegError

MuxProgressCallback = Callable[[float], None]

_TAIL_LINES = 25


@dataclass(frozen=True, slots=True)
class MuxResult:
    """병합 결과."""

    output_path: Path
    command: tuple[str, ...]


def _build_command(
    ffmpeg: str,
    video_path: Path,
    audio_path: Path | None,
    output_path: Path,
) -> list[str]:
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    command += ["-i", str(video_path)]
    if audio_path is not None:
        command += ["-i", str(audio_path)]

    command += ["-c", "copy"]

    if audio_path is not None:
        command += ["-map", "0:v:0", "-map", "1:a:0"]

    if output_path.suffix.lower() == ".mp4":
        # TS 안의 AAC 를 mp4 로 옮길 때 필요한 비트스트림 변환
        command += ["-bsf:a", "aac_adtstoasc"]
        # 스트리밍 재생과 부분 재생을 위해 moov 를 앞으로
        command += ["-movflags", "+faststart"]

    command += ["-progress", "pipe:1", "-nostats", str(output_path)]
    return command


async def _run(command: list[str], on_progress: MuxProgressCallback | None,
               total_duration: float | None) -> tuple[int, str]:
    """ffmpeg 을 실행하고 (종료코드, stderr 꼬리) 를 돌려준다."""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def _pump_progress() -> None:
        if process.stdout is None:
            return
        async for raw in process.stdout:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line.startswith("out_time_ms=") or not on_progress:
                continue
            value = line.split("=", 1)[1]
            if not value.isdigit():
                continue
            seconds = int(value) / 1_000_000
            if total_duration and total_duration > 0:
                on_progress(min(1.0, seconds / total_duration))

    stderr_chunks: list[str] = []

    async def _pump_stderr() -> None:
        if process.stderr is None:
            return
        async for raw in process.stderr:
            stderr_chunks.append(raw.decode("utf-8", errors="replace").rstrip())

    await asyncio.gather(_pump_progress(), _pump_stderr())
    returncode = await process.wait()
    return returncode, "\n".join(stderr_chunks[-_TAIL_LINES:])


async def mux(
    *,
    ffmpeg: str,
    video_path: Path,
    output_path: Path,
    audio_path: Path | None = None,
    total_duration: float | None = None,
    on_progress: MuxProgressCallback | None = None,
) -> MuxResult:
    """영상(+오디오)을 최종 컨테이너로 병합한다."""
    if not video_path.exists():
        raise FFmpegError(f"병합할 영상 파일이 없습니다: {video_path}")
    if audio_path is not None and not audio_path.exists():
        raise FFmpegError(f"병합할 오디오 파일이 없습니다: {audio_path}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    command = _build_command(ffmpeg, video_path, audio_path, output_path)

    try:
        returncode, stderr_tail = await _run(command, on_progress, total_duration)
    except OSError as exc:
        raise FFmpegError(f"ffmpeg 실행에 실패했습니다: {ffmpeg}", hint=str(exc)) from exc

    if returncode != 0:
        raise FFmpegError(
            f"ffmpeg 병합에 실패했습니다 (종료코드 {returncode}).",
            hint=stderr_tail or "자세한 원인을 ffmpeg 이 알려주지 않았습니다.",
        )

    if not output_path.exists() or output_path.stat().st_size == 0:
        raise FFmpegError(
            "ffmpeg 이 성공했다고 보고했지만 결과 파일이 비어 있습니다.",
            hint=stderr_tail,
        )

    return MuxResult(output_path=output_path, command=tuple(command))
