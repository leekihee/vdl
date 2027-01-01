"""명령줄 인터페이스."""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Iterator

import httpx
from rich.console import Console
from rich.prompt import Prompt

from . import __version__
from .config import Config
from .detect.browser_session import forget_login, has_saved_login, login
from .errors import ConfigError, VdlError
from .ffmpeg_setup import ffmpeg_version, find_ffmpeg
from .http_client import open_client
from .pipeline import SUBTITLE_MODES, DownloadRequest, inspect, run_download
from .progress import Reporter
from .units import parse_rate, parse_span

_EPILOG = """\
예시:
  vdl "https://example.com/watch/123"              최고 화질로 바로 받기
  vdl "https://example.com/watch/123" --ask        탐지 후 화질을 골라 받기
  vdl "https://example.com/watch/123" -q 720p      720p 로 받기
  vdl "https://example.com/watch/123" --list       무엇이 있는지만 확인
  vdl "https://cdn.example.com/x/master.m3u8"      매니페스트 주소 직접 입력
  vdl "https://example.com/watch/123" --headed     브라우저를 보면서 디버깅
  vdl 주소1 주소2 -i list.txt --best               여러 개를 차례로 받기
  vdl "https://example.com/watch/123" --audio mp3  소리만 저장
  vdl "https://example.com/watch/123" --subs file  자막을 .srt 로 함께 저장
  vdl "https://example.com/live" --record 30m      라이브 30분 녹화
  vdl --login "https://example.com/login"          로그인 세션 저장

DRM(Widevine/PlayReady/FairPlay)이 걸린 스트림은 받을 수 없습니다.
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vdl",
        description="웹페이지에서 스트리밍 동영상 소스를 찾아 로컬에 내려받습니다.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "urls", nargs="*", metavar="주소",
        help="동영상이 있는 페이지 주소 (또는 매니페스트 주소). 여러 개 가능",
    )
    parser.add_argument(
        "-i", "--input-file", default=None,
        help="주소 목록 파일 (한 줄에 하나, # 은 주석)",
    )
    parser.add_argument(
        "--version", action="version", version=f"vdl {__version__}"
    )

    picking = parser.add_argument_group("선택")
    picking.add_argument(
        "-q", "--quality", default=None,
        help="화질 지정: best / worst / 720p 등 (기본값: best)",
    )
    picking.add_argument(
        "--ask", action="store_true", help="탐지한 화질 목록에서 직접 고릅니다"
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

    _add_media_options(parser)

    _add_behavior_options(parser)
    _add_login_options(parser)
    _add_tuning_options(parser)
    return parser


def _add_behavior_options(parser: argparse.ArgumentParser) -> None:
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


def _add_media_options(parser: argparse.ArgumentParser) -> None:
    media = parser.add_argument_group("오디오 / 자막 / 라이브")
    media.add_argument(
        "--audio", choices=["m4a", "mp3"], default=None, help="소리만 저장합니다"
    )
    media.add_argument(
        "--subs", choices=SUBTITLE_MODES, default="none",
        help="자막: file 은 .srt 로 저장, embed 는 영상에 포함 (기본값: none)",
    )
    media.add_argument(
        "--sub-lang", default="", help="받을 자막 언어, 쉼표로 구분 (기본값: 전부)"
    )
    media.add_argument(
        "--record", default=None, metavar="시간",
        help="라이브 녹화 시간: 30m, 1h20m, 01:30:00 (기본값: Ctrl+C 까지)",
    )


def _add_login_options(parser: argparse.ArgumentParser) -> None:
    login = parser.add_argument_group("로그인")
    login.add_argument(
        "--login", action="store_true",
        help="브라우저 창에서 직접 로그인해 세션을 저장합니다 (받지는 않음)",
    )
    login.add_argument(
        "--use-login", action="store_true", help="저장한 로그인 세션으로 받습니다"
    )
    login.add_argument(
        "--forget-login", action="store_true", help="저장한 로그인 세션을 지웁니다"
    )
    login.add_argument(
        "--cookies", default=None, metavar="파일", help="Netscape 형식 cookies.txt 사용"
    )


def _add_tuning_options(parser: argparse.ArgumentParser) -> None:
    tuning = parser.add_argument_group("세부 설정")
    tuning.add_argument(
        "--limit-rate", default=None, metavar="속도",
        help="전체 속도 제한 (예: 2M, 500K, 초당)",
    )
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
        max_rate=parse_rate(args.limit_rate) if args.limit_rate else None,
        cookies_file=args.cookies,
        use_profile=args.use_login,
    )


def _request_from_args(args: argparse.Namespace, url: str) -> DownloadRequest:
    quality = args.quality or "best"
    return DownloadRequest(
        url=url,
        quality=quality,
        language=args.lang,
        output_name=args.name,
        container=args.container,
        force_browser=args.browser,
        skip_browser=args.no_browser,
        source_index=args.source,
        variant_index=args.number,
        audio_format=f".{args.audio}" if args.audio else None,
        subtitles=args.subs,
        subtitle_languages=tuple(x for x in args.sub_lang.split(",") if x.strip()),
        live_seconds=parse_span(args.record) if args.record else None,
    )


def _should_prompt(args: argparse.Namespace) -> bool:
    """화질을 물어봐야 하는 상황인지 판단한다."""
    if args.yes or args.best or args.quality or args.number is not None:
        return False
    if args.audio:
        return False
    return args.ask and sys.stdin.isatty()


def _ask_variant(reporter: Reporter, count: int) -> int:
    choices = [str(i) for i in range(1, count + 1)]
    try:
        answer = Prompt.ask(
            "받을 화질 번호를 고르세요", choices=choices, default="1",
            console=reporter.console,
        )
    except EOFError:  # Windows 의 NUL 은 터미널로 보이지만 입력이 없다
        reporter.warn("입력을 받을 수 없어 최고 화질로 받습니다.")
        return 1
    return int(answer)


@contextmanager
def _stop_on_interrupt(stop: asyncio.Event, reporter: Reporter) -> Iterator[None]:
    """녹화 중 첫 Ctrl+C 는 '중지하고 저장' 으로 바꾼다. 두 번째는 그대로 중단."""
    loop = asyncio.get_running_loop()
    previous = signal.getsignal(signal.SIGINT)

    def _handle(signum: int, frame: object) -> None:
        if reporter.is_recording and not stop.is_set():
            loop.call_soon_threadsafe(stop.set)
        elif callable(previous):
            previous(signum, frame)

    signal.signal(signal.SIGINT, _handle)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


async def _download_one(
    args: argparse.Namespace,
    url: str,
    client: httpx.AsyncClient,
    config: Config,
    reporter: Reporter,
) -> None:
    request = _request_from_args(args, url)
    inspection = await inspect(request, client, config, reporter)
    reporter.show_variants(inspection.rows, inspection.info)

    if args.list:
        reporter.info("\n--list 모드이므로 여기서 멈춥니다.")
        return

    if _should_prompt(args) and inspection.rows:
        picked = _ask_variant(reporter, len(inspection.rows))
        request = replace(request, variant_index=picked)

    ffmpeg = find_ffmpeg(config.ffmpeg_path)
    reporter.step(f"ffmpeg: {ffmpeg_version(ffmpeg)}")

    stop = asyncio.Event()
    with _stop_on_interrupt(stop, reporter):
        output_path = await run_download(
            request, inspection, client, config, reporter, stop
        )

    size_mb = output_path.stat().st_size / (1024 * 1024)
    reporter.success(f"{output_path}  ({size_mb:,.1f} MB)")


async def _run(args: argparse.Namespace, urls: tuple[str, ...]) -> int:
    reporter = Reporter(Console(), quiet=args.quiet)
    config = _config_from_args(args)

    if args.login:
        reporter.info("열린 창에서 로그인한 뒤 창을 닫으세요.")
        await login(urls[0], config)
        reporter.success("로그인 세션을 저장했습니다. --use-login 으로 쓰세요.")
        return 0
    if args.use_login and not has_saved_login():
        raise ConfigError(
            "저장된 로그인 세션이 없습니다.", hint="먼저 vdl --login 주소 를 실행하세요."
        )

    failed: list[str] = []
    async with open_client(config) as client:
        for position, url in enumerate(urls, start=1):
            if len(urls) > 1:
                reporter.info(f"\n[bold]({position}/{len(urls)})[/bold] {url}")
            try:
                await _download_one(args, url, client, config, reporter)
            except VdlError as exc:
                if len(urls) == 1:
                    raise
                # 하나가 실패해도 나머지는 계속 받는다
                reporter.error(str(exc))
                failed.append(url)

    if len(urls) > 1:
        reporter.info(f"\n{len(urls)}개 중 {len(urls) - len(failed)}개를 마쳤습니다.")
        for url in failed:
            reporter.info(f"  실패: {url}")
    return 1 if failed else 0


def _collect_urls(args: argparse.Namespace) -> tuple[str, ...]:
    """인자와 목록 파일의 주소를 합친다. 중복은 한 번만."""
    urls = list(args.urls)
    if args.input_file:
        try:
            text = Path(args.input_file).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigError(
                f"주소 목록을 읽을 수 없습니다: {args.input_file}", hint=str(exc)
            ) from exc
        lines = (line.strip() for line in text.splitlines())
        urls.extend(line for line in lines if line and not line.startswith("#"))
    return tuple(dict.fromkeys(urls))


def _check_combination(
    parser: argparse.ArgumentParser, args: argparse.Namespace, urls: tuple[str, ...]
) -> None:
    if args.browser and args.no_browser:
        parser.error("--browser 와 --no-browser 는 함께 쓸 수 없습니다.")
    if args.use_login and args.no_browser:
        parser.error("--use-login 은 브라우저가 필요해 --no-browser 와 함께 쓸 수 없습니다.")
    if not urls:
        parser.error("받을 주소를 넣어주세요.")
    if args.name and len(urls) > 1:
        parser.error("--name 은 주소가 하나일 때만 쓸 수 있습니다.")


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

    console = Console(stderr=True)
    try:
        if args.forget_login:
            removed = forget_login()
            console.print("로그인 세션을 지웠습니다." if removed else "저장된 세션이 없습니다.")
            return 0
        urls = _collect_urls(args)
        _check_combination(parser, args, urls)
        return asyncio.run(_run(args, urls))
    except VdlError as exc:
        console.print(f"[red]오류[/red] {exc}")
        return 1
    except KeyboardInterrupt:
        console.print("\n[yellow]중단했습니다.[/yellow] 다시 실행하면 이어받습니다.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
