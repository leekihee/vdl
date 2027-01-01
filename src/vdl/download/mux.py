"""ffmpeg 후처리: 병합, 자막 삽입, 오디오 추출.

받아온 조각들은 TS 나 fMP4 스트림이라 그대로는 일반 플레이어에서
탐색(seek)이 안 되는 경우가 많다. 재인코딩 없이 컨테이너만 바꾸므로
포장지를 가는 것처럼 빠르고 화질 손실도 없다.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from ..errors import FFmpegError
from ..naming import unique_path

MuxProgressCallback = Callable[[float], None]

_TAIL_LINES = 25

# mp4/mkv 는 ISO 639-2 세 글자 언어 코드를 쓴다
_LANGUAGE_CODES = {
    "ko": "kor", "en": "eng", "ja": "jpn", "zh": "zho", "es": "spa", "fr": "fra",
    "de": "deu", "it": "ita", "pt": "por", "ru": "rus", "vi": "vie", "th": "tha",
    "id": "ind", "ar": "ara", "hi": "hin", "tr": "tur", "pl": "pol", "nl": "nld",
}

_AUDIO_ENCODERS = {
    ".mp3": ("libmp3lame", "-q:a", "2"),
    ".m4a": ("aac", "-b:a", "192k"),
}


@dataclass(frozen=True, slots=True)
class SubtitleFile:
    """영상에 넣을 SRT 파일."""

    path: Path
    language: str | None = None


@dataclass(frozen=True, slots=True)
class MediaFiles:
    """받아온 재료. 각 목록은 시간 순서대로 이어질 조각들이다."""

    work_dir: Path
    video: tuple[Path, ...] = ()
    audio: tuple[Path, ...] = ()
    duration: float | None = None
    # 영상과 음성이 서로 다른 시점에서 시작할 때(라이브) 원래 시각을 지킨다
    keep_timestamps: bool = False
    is_live: bool = False


async def _run(
    command: Sequence[str],
    on_progress: MuxProgressCallback | None,
    total_duration: float | None,
) -> tuple[int, str]:
    """ffmpeg 을 실행하고 (종료코드, stderr 꼬리) 를 돌려준다."""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def _pump_progress() -> None:
        async for raw in process.stdout:
            name, _, value = raw.decode("utf-8", errors="replace").strip().partition("=")
            if name != "out_time_ms" or not on_progress or not value.isdigit():
                continue
            if total_duration and total_duration > 0:
                on_progress(min(1.0, int(value) / 1_000_000 / total_duration))

    stderr_lines: list[str] = []

    async def _pump_stderr() -> None:
        async for raw in process.stderr:
            stderr_lines.append(raw.decode("utf-8", errors="replace").rstrip())

    try:
        await asyncio.gather(_pump_progress(), _pump_stderr())
        returncode = await process.wait()
    finally:
        # 취소되었을 때 ffmpeg 이 혼자 남아 파일을 붙들지 않게 한다
        if process.returncode is None:
            process.kill()
            await process.wait()
    return returncode, "\n".join(stderr_lines[-_TAIL_LINES:])


async def _ffmpeg(
    ffmpeg: str,
    arguments: Sequence[str],
    output: Path,
    *,
    on_progress: MuxProgressCallback | None = None,
    total_duration: float | None = None,
) -> Path:
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        *arguments,
        "-progress", "pipe:1", "-nostats", str(output),
    ]
    try:
        returncode, tail = await _run(command, on_progress, total_duration)
    except OSError as exc:
        raise FFmpegError(f"ffmpeg 실행에 실패했습니다: {ffmpeg}", hint=str(exc)) from exc

    if returncode != 0:
        raise FFmpegError(
            f"ffmpeg 처리에 실패했습니다 (종료코드 {returncode}).",
            hint=tail or "자세한 원인을 ffmpeg 이 알려주지 않았습니다.",
        )
    if not output.exists() or output.stat().st_size == 0:
        raise FFmpegError(
            "ffmpeg 이 성공했다고 보고했지만 결과 파일이 비어 있습니다.", hint=tail
        )
    return output


async def _join(
    ffmpeg: str, groups: Sequence[tuple[Path, ...]], work_dir: Path, label: str
) -> Path:
    """여러 조각을 하나의 mp4 로 잇는다. 한 묶음은 함께 재생될 파일들이다."""
    names: list[str] = []
    for number, group in enumerate(groups):
        piece = work_dir / f"{label}-{number:03d}.mp4"
        inputs = [arg for path in group for arg in ("-i", str(path))]
        maps = [arg for i in range(len(group)) for arg in ("-map", f"{i}:v:0?")]
        maps += [arg for i in range(len(group)) for arg in ("-map", f"{i}:a:0?")]
        await _ffmpeg(ffmpeg, [*inputs, *maps, "-c", "copy"], piece)
        names.append(piece.name)

    listing = work_dir / f"{label}.txt"
    listing.write_text(
        "".join(f"file '{name}'\n" for name in names), encoding="utf-8"
    )
    joined = work_dir / f"{label}.mp4"
    return await _ffmpeg(
        ffmpeg,
        ["-f", "concat", "-safe", "0", "-i", str(listing), "-map", "0", "-c", "copy"],
        joined,
    )


async def _single_inputs(ffmpeg: str, media: MediaFiles) -> list[Path]:
    """조각이 여럿이면 먼저 이어서, 영상/음성 입력을 하나씩으로 만든다."""
    video, audio = media.video, media.audio
    if len(video) > 1 and len(video) == len(audio):
        # 구간마다 짝지어 이으면 구간 길이 차이로 싱크가 밀리지 않는다
        pairs = list(zip(video, audio))
        return [await _join(ffmpeg, pairs, media.work_dir, "joined")]

    inputs: list[Path] = []
    for label, parts in (("video", video), ("audio", audio)):
        if len(parts) > 1:
            groups = [(part,) for part in parts]
            inputs.append(await _join(ffmpeg, groups, media.work_dir, label))
        else:
            inputs.extend(parts)
    return inputs


def _language_code(language: str | None) -> str:
    base = (language or "").split("-", 1)[0].lower()
    return _LANGUAGE_CODES.get(base, base if len(base) == 3 else "und")


def _mux_arguments(
    inputs: Sequence[Path],
    subtitles: Sequence[SubtitleFile],
    suffix: str,
    keep_timestamps: bool,
) -> list[str]:
    arguments: list[str] = ["-copyts"] if keep_timestamps else []
    for path in (*inputs, *(s.path for s in subtitles)):
        arguments += ["-i", str(path)]

    # 음성이 따로 있으면 그쪽을, 아니면 영상 파일에 든 것을 쓴다
    audio_input = 1 if len(inputs) > 1 else 0
    arguments += ["-map", "0:v:0?", "-map", f"{audio_input}:a:0?"]
    for offset, subtitle in enumerate(subtitles):
        arguments += ["-map", f"{len(inputs) + offset}:s:0"]
        arguments += [
            f"-metadata:s:s:{offset}", f"language={_language_code(subtitle.language)}",
        ]

    arguments += ["-c", "copy"]
    if subtitles:
        arguments += ["-c:s", "mov_text" if suffix in {".mp4", ".m4v", ".mov"} else "srt"]
    if keep_timestamps:
        arguments += ["-avoid_negative_ts", "make_zero"]
    if suffix in {".mp4", ".m4v", ".mov"}:
        # 부분 재생을 위해 색인을 앞으로 옮긴다
        arguments += ["-movflags", "+faststart"]
    return arguments


async def mux(
    media: MediaFiles,
    output_path: Path,
    *,
    ffmpeg: str,
    subtitles: Sequence[SubtitleFile] = (),
    on_progress: MuxProgressCallback | None = None,
) -> Path:
    """영상(+음성, 자막)을 최종 컨테이너로 만든다. 실제 저장 경로를 돌려준다."""
    inputs = await _single_inputs(ffmpeg, media)
    if not inputs:
        raise FFmpegError("병합할 파일이 없습니다.")
    suffix = output_path.suffix.lower()
    # 완성된 뒤에만 최종 이름을 준다. 취소해도 반쪽 파일이 남지 않는다.
    finished = await _ffmpeg(
        ffmpeg,
        _mux_arguments(inputs, subtitles, suffix, media.keep_timestamps),
        media.work_dir / f"finished{suffix}",
        on_progress=on_progress,
        total_duration=media.duration,
    )
    return publish(finished, output_path)


async def extract_audio(
    media: MediaFiles,
    output_path: Path,
    *,
    ffmpeg: str,
    on_progress: MuxProgressCallback | None = None,
) -> Path:
    """소리만 뽑아 m4a 또는 mp3 로 저장한다."""
    suffix = output_path.suffix.lower()
    if suffix not in _AUDIO_ENCODERS:
        raise FFmpegError(f"지원하지 않는 오디오 형식입니다: {suffix}")

    inputs = await _single_inputs(ffmpeg, media)
    if not inputs:
        raise FFmpegError("오디오를 뽑을 파일이 없습니다.")
    source = ["-i", str(inputs[-1]), "-map", "0:a:0", "-vn"]
    target = media.work_dir / f"finished{suffix}"
    encode = [*source, "-c:a", *_AUDIO_ENCODERS[suffix]]
    options = {"on_progress": on_progress, "total_duration": media.duration}

    if suffix == ".m4a":
        try:
            # 이미 AAC 면 그대로 옮긴다. 음질 손실이 없다.
            await _ffmpeg(ffmpeg, [*source, "-c:a", "copy"], target, **options)
            return publish(target, output_path)
        except FFmpegError:
            pass  # m4a 에 담을 수 없는 코덱이면 아래에서 변환한다
    await _ffmpeg(ffmpeg, encode, target, **options)
    return publish(target, output_path)


def publish(finished: Path, output_path: Path) -> Path:
    """완성본을 최종 위치로 옮긴다. 그 사이 같은 이름이 생겼으면 비켜 간다."""
    final = unique_path(output_path)
    finished.replace(final)
    return final
