"""명령줄 인터페이스."""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import replace

from rich.console import Console
from rich.prompt import Prompt

from . import __version__
from .config import Config
from .errors import VdlError
from .ffmpeg_setup import ffmpeg_version, find_ffmpeg
from .http_client import open_client
from .pipeline import DownloadRequest, inspect, run_download
from .progress import Reporter

_EPILOG = """\
예시:
  vdl "https://example.com/watch/123"              탐지 후 화질을 골라 받기
  vdl "https://example.com/watch/123" --best       최고 화질로 바로 받기
  vdl "https://example.com/watch/123" -q 720p -y   720p 로 묻지 않고 받기
  vdl "https://example.com/watch/123" --list       무엇이 있는지만 확인
  vdl "https://cdn.example.com/x/master.m3u8"      매니페스트 주소 직접 입력
  vdl "https://example.com/watch/123" --headed     브라우저를 보면서 디버깅

DRM(Widevine/PlayReady/FairPlay)이 걸린 스트림은 받을 수 없습니다.
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vdl",
        description="웹페이지에서 스트리밍 동영상 소스를 찾아 로컬에 내려받습니다.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("url", help="동영상이 있는 페이지 주소 (또는 매니페스트 주소)")
    parser.add_argument(
        "--version", action="version", version=f"vdl {__version__}"
    )

    picking = parser.add_argument_group("선택")
    picking.add_argument(
        "-q", "--quality", default=None,
        help="화질 지정: best / worst / 720p 등 (기본값: 물어봄)",
    )
    picking.add_argument("--best", action="store_true", help="-q best 와 같습니다")
    picking.add_argument(
        "-n", "--number", type=int, default=None, help="화질 목록의 번호로 선택"
    )
    picking.add_argument(
        "-s", "--source", type=int, default=None,
        help="소스가 여러 개일 때 번호로 선택 (기본값: 1번)",
    )
    picking.add_argument("--lang", default=None, help="오디오 언어 (예: ko, en)")

    output = parser.add_argument_group("출력")
    output.add_argument(
        "-o", "--output", default=None, help="저장할 폴더 (기본값: ./downloads)"
    )
    output.add_argument("--name", default=None, help="저장할 파일 이름")
    output.add_argument(
        "--container", default=".mp4", help="최종 컨테이너 (기본값: .mp4)"
    )

    behavior = parser.add_argument_group("동작")
    behavior.add_argument(
        "-l", "--list", action="store_true", help="탐지 결과만 보고 받지 않습니다"
    )
    behavior.add_argument(
        "-y", "--yes", action="store_true", help="묻지 않고 진행합니다"
    )
    behavior.add_argument(
        "--browser", action="store_true", help="정적 분석을 건너뛰고 바로 브라우저 사용"
    )
    behavior.add_argument(
        "--no-browser", action="store_true", help="브라우저를 사용하지 않습니다"
    )
    behavior.add_argument(
        "--headed", action="store_true", help="브라우저 창을 띄워서 보여줍니다"
    )
    behavior.add_argument("--quiet", action="store_true", help="진행 표시를 줄입니다")

    tuning = parser.add_argument_group("세부 설정")
    tuning.add_argument(
        "-c", "--concurrency", type=int, default=None,
        help="동시 다운로드 수 (기본값: 8)",
    )
    tuning.add_argument(
        "--retries", type=int, default=None, help="실패 시 재시도 횟수 (기본값: 4)"
    )
    tuning.add_argument(
        "--timeout", type=float, default=None, help="요청 제한시간(초) (기본값: 30)"
    )
    tuning.add_argument(
        "--wait", type=float, default=None,
        help="브라우저 탐지 대기시간(초) (기본값: 8)",
    )
    tuning.add_argument("--ffmpeg", default=None, help="ffmpeg 실행파일 경로")
    tuning.add_argument(
        "--keep-temp", action="store_true", help="임시 세그먼트 폴더를 남깁니다"
    )
    tuning.add_argument(
        "--insecure", action="store_true", help="TLS 인증서 검증을 건너뜁니다"
    )

    return parser


def _config_from_args(args: argparse.Namespace) -> Config:
    return Config.create(
        output_dir=args.output,
        concurrency=args.concurrency,
        timeout=args.timeout,
        retries=args.retries,
        browser_wait=args.wait,
        headed=args.headed,
        keep_temp=args.keep_temp,
        ffmpeg_path=args.ffmpeg,
        verify_tls=not args.insecure,
    )


def _request_from_args(args: argparse.Namespace) -> DownloadRequest:
    quality = args.quality or "best"
    return DownloadRequest(
        url=args.url,
        quality=quality,
        language=args.lang,
        output_name=args.name,
        container=args.container,
        force_browser=args.browser,
        skip_browser=args.no_browser,
        source_index=args.source,
        variant_index=args.number,
    )


def _should_prompt(args: argparse.Namespace) -> bool:
    """화질을 물어봐야 하는 상황인지 판단한다."""
    if args.yes or args.best or args.quality or args.number is not None:
        return False
    return sys.stdin.isatty()


def _ask_variant(reporter: Reporter, count: int) -> int:
    choices = [str(i) for i in range(1, count + 1)]
    answer = Prompt.ask(
        "받을 화질 번호를 고르세요", choices=choices, default="1",
        console=reporter.console,
    )
    return int(answer)


async def _run(args: argparse.Namespace) -> int:
    console = Console()
    reporter = Reporter(console, quiet=args.quiet)
    config = _config_from_args(args)
    request = _request_from_args(args)

    async with open_client(config) as client:
        inspection = await inspect(request, client, config, reporter)
        reporter.show_variants(inspection.rows, inspection.info)

        if args.list:
            reporter.info("\n--list 모드이므로 여기서 멈춥니다.")
            return 0

        if _should_prompt(args):
            picked = _ask_variant(reporter, len(inspection.rows))
            request = replace(request, variant_index=picked)

        ffmpeg = find_ffmpeg(config.ffmpeg_path)
        reporter.step(f"ffmpeg: {ffmpeg_version(ffmpeg)}")

        output_path = await run_download(
            request, inspection, client, config, reporter
        )

    size_mb = output_path.stat().st_size / (1024 * 1024)
    reporter.success(f"{output_path}  ({size_mb:,.1f} MB)")
    return 0


def main(argv: list[str] | None = None) -> int:
    """진입점. 종료 코드를 돌려준다."""
    # 윈도우 콘솔에서 한글이 깨지지 않도록
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                pass

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.browser and args.no_browser:
        parser.error("--browser 와 --no-browser 는 함께 쓸 수 없습니다.")

    console = Console(stderr=True)
    try:
        return asyncio.run(_run(args))
    except VdlError as exc:
        console.print(f"[red]오류[/red] {exc}")
        return 1
    except KeyboardInterrupt:
        console.print("\n[yellow]중단했습니다.[/yellow] 다시 실행하면 이어받습니다.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
