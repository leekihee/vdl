"""명령줄 옵션과 여러 주소 처리 테스트."""

from __future__ import annotations

import time

import pytest

from vdl.cli import _ask_variant, _should_prompt, build_parser, main
from vdl.errors import ConfigError
from vdl.progress import Reporter, SpeedMeter, format_eta
from vdl.ratelimit import RateLimiter
from vdl.units import parse_rate, parse_span

from .local_server import serve


@pytest.mark.parametrize(
    "raw,expected", [("2M", 2 * 1024**2), ("500k", 512_000), ("1.5MB/s", 1.5 * 1024**2)]
)
def test_rate(raw, expected):
    assert parse_rate(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [("30m", 1800), ("1h20m", 4800), ("90", 90), ("01:30:00", 5400), ("2:30", 150)],
)
def test_span(raw, expected):
    assert parse_span(raw) == expected


@pytest.mark.parametrize("raw", ["", "abc", "0", "-5"])
def test_bad_span(raw):
    with pytest.raises(ConfigError):
        parse_span(raw)


async def test_rate_limit_is_respected():
    limiter = RateLimiter(100_000)
    began = time.monotonic()
    for _ in range(5):
        await limiter.consume(10_000)
    assert 0.4 <= time.monotonic() - began < 1.0


def test_speed_ignores_resumed_bytes():
    now = {"t": 0.0}
    meter = SpeedMeter(clock=lambda: now["t"])
    meter.add(0, 0.0)
    meter.add(0, 0.5)  # 이어받기로 절반을 건너뜀
    now["t"] = 2.0
    meter.add(2_000_000, 0.6)
    assert meter.bytes_per_second == 1_000_000
    assert meter.seconds_left == pytest.approx(8.0)
    assert format_eta(61) == "1분 2초 남음"


@pytest.mark.parametrize(
    "argv",
    [[], ["--name", "a", "http://x/1", "http://x/2"], ["--use-login", "--no-browser", "http://x"]],
)
def test_bad_combinations(argv):
    with pytest.raises(SystemExit):
        main(argv)


def test_batch_continues_after_a_failure(tmp_path, capsys):
    routes = {"/a.mp4": (200, "video/mp4", b"A" * 100), "/b.mp4": (200, "video/mp4", b"B" * 50)}
    with serve(routes) as (base, _):
        listing = tmp_path / "list.txt"
        listing.write_text(f"# 목록\n{base}/missing.mp4\n\n{base}/b.mp4\n", encoding="utf-8")
        code = main(
            [f"{base}/a.mp4", "-i", str(listing), "-y", "--retries", "0", "-o", str(tmp_path)]
        )
    assert code == 1
    assert (tmp_path / "a.mp4").read_bytes() == b"A" * 100
    assert (tmp_path / "b.mp4").read_bytes() == b"B" * 50
    assert "3개 중 2개" in capsys.readouterr().out
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".vdl-")]


def test_forget_login_without_session(capsys):
    assert main(["--forget-login"]) == 0


async def test_first_interrupt_saves_the_recording_second_one_aborts():
    import asyncio
    import signal

    from vdl.cli import _stop_on_interrupt
    from vdl.progress import Reporter

    original = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        reporter, stop = Reporter(quiet=True), asyncio.Event()
        with _stop_on_interrupt(stop, reporter):
            with pytest.raises(KeyboardInterrupt):
                signal.raise_signal(signal.SIGINT)  # 녹화 중이 아니면 바로 중단
            reporter.is_recording = True
            signal.raise_signal(signal.SIGINT)
            await asyncio.wait_for(stop.wait(), timeout=2)
            with pytest.raises(KeyboardInterrupt):
                signal.raise_signal(signal.SIGINT)
        assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    finally:
        signal.signal(signal.SIGINT, original)


@pytest.mark.parametrize(
    "options, expected",
    [
        ([], False),
        (["--ask"], True),
        (["--ask", "-y"], False),
        (["--ask", "-q", "720p"], False),
        (["--ask", "--audio", "mp3"], False),
    ],
)
def test_quality_is_asked_only_on_request(monkeypatch, options, expected):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    args = build_parser().parse_args(["https://example.com", *options])
    assert _should_prompt(args) is expected


def test_question_without_an_answer_means_best(monkeypatch):
    def no_input(*_args):
        raise EOFError

    monkeypatch.setattr("builtins.input", no_input)
    assert _ask_variant(Reporter(), 3) == 1
