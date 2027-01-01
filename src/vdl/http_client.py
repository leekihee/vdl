"""공용 HTTP 클라이언트.

- OS 인증서 저장소를 쓰도록 truststore 를 주입한다. 기업 프록시나 백신이
  TLS 를 가로채는 환경에서 certifi 번들만으로는 검증이 실패하기 때문이다.
- 탐지 단계에서 확보한 RequestContext(헤더)를 모든 요청에 재사용한다.
- 일시적 실패(네트워크 오류, 5xx, 429)는 지수 백오프로 재시도한다.
"""

from __future__ import annotations

import asyncio
import random
from contextlib import asynccontextmanager
from typing import AsyncIterator, Callable

import httpx

from .config import Config
from .errors import DownloadError
from .models import RequestContext
from .ratelimit import SHARED

# 새로 받은 바이트 수 (재시도로 버려지면 음수)
BytesCallback = Callable[[int], None]

RETRY_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
_MAX_BACKOFF = 20.0

_trust_injected = False


def enable_system_trust() -> bool:
    """Python 이 OS 인증서 저장소를 쓰도록 만든다. 한 번만 수행된다."""
    global _trust_injected
    if _trust_injected:
        return True
    try:
        import truststore

        truststore.inject_into_ssl()
        _trust_injected = True
        return True
    except Exception:
        # truststore 가 없어도 기본 certifi 로 동작은 시도한다
        return False


def backoff_delay(attempt: int) -> float:
    """지수 백오프 + 지터. 동시에 재시도가 몰리는 것을 막는다."""
    base = min(_MAX_BACKOFF, 0.5 * (2**attempt))
    return base * (0.5 + random.random() * 0.5)


@asynccontextmanager
async def open_client(config: Config) -> AsyncIterator[httpx.AsyncClient]:
    """설정에 맞춘 AsyncClient 를 연다."""
    enable_system_trust()
    SHARED.rate = config.max_rate

    limits = httpx.Limits(
        max_connections=max(config.concurrency * 2, 16),
        max_keepalive_connections=max(config.concurrency, 8),
        # 예방 조치. 간헐적 ReadError 의 원인으로 확인된 것은 아니다.
        keepalive_expiry=5.0,
    )
    # 연결 수립 단계의 일시적 실패는 전송 계층에서 먼저 흡수한다.
    transport = httpx.AsyncHTTPTransport(
        retries=2, limits=limits, verify=config.verify_tls
    )

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(config.timeout, connect=min(config.timeout, 15.0)),
        follow_redirects=True,
        limits=limits,
        verify=config.verify_tls,
        headers=config.base_headers,
        transport=transport,
    ) as client:
        yield client


def build_headers(
    config: Config,
    context: RequestContext | None = None,
    *,
    url: str,
) -> dict[str, str]:
    """기본 헤더 + 탐지 시점 헤더. 인증 정보는 url 에 허용된 것만 붙는다."""
    headers = dict(config.base_headers)
    if context:
        headers.update(context.headers_for(url))
    return headers


async def request_bytes(
    client: httpx.AsyncClient,
    url: str,
    *,
    config: Config,
    context: RequestContext | None = None,
    byte_range: tuple[int, int] | None = None,
    on_bytes: BytesCallback | None = None,
) -> bytes:
    """재시도를 포함해 URL 내용을 바이트로 받아온다.

    on_bytes 는 받는 동안 증가분을 알려준다. 시도가 실패하면 그만큼을
    음수로 되돌려 합계가 실제로 확보한 양과 맞도록 한다.
    """
    headers = build_headers(config, context, url=url)
    if byte_range:
        start, length = byte_range
        headers["range"] = f"bytes={start}-{start + length - 1}"

    last_error = "알 수 없는 오류"
    for attempt in range(config.retries + 1):
        try:
            async with client.stream("GET", url, headers=headers) as response:
                if response.status_code < 400:
                    return await _read_body(response, byte_range, on_bytes)
                last_error = f"HTTP {response.status_code}"
                if response.status_code not in RETRY_STATUS:
                    raise DownloadError(
                        f"요청이 거부되었습니다 ({last_error}): {url}",
                        hint=status_hint(response.status_code),
                    )
        except httpx.HTTPError as exc:
            last_error = describe_exception(exc)
        except _IncompleteBody as exc:
            last_error = str(exc)

        if attempt < config.retries:
            await asyncio.sleep(backoff_delay(attempt))

    raise DownloadError(
        f"{config.retries + 1}번 시도했지만 실패했습니다 ({last_error}): {url}",
        hint="네트워크 상태를 확인하거나 --retries 를 늘려보세요.",
    )


class _IncompleteBody(Exception):
    """요청한 범위보다 적게 왔을 때. 재시도 대상이다."""


async def _read_body(
    response: httpx.Response,
    byte_range: tuple[int, int] | None,
    on_bytes: BytesCallback | None,
) -> bytes:
    """본문을 끝까지 읽고, 범위를 요청했다면 길이까지 확인한다."""
    received = bytearray()
    try:
        async for chunk in response.aiter_bytes():
            received.extend(chunk)
            if on_bytes:
                on_bytes(len(chunk))
            await SHARED.consume(len(chunk))
        return _select_range(bytes(received), response.status_code, byte_range)
    except BaseException:
        if on_bytes:
            on_bytes(-len(received))
        raise


def _select_range(
    body: bytes, status: int, byte_range: tuple[int, int] | None
) -> bytes:
    if byte_range is None:
        return body
    start, length = byte_range
    # 200 이면 서버가 Range 를 무시하고 전체를 보낸 것이다
    data = body if status == 206 else body[start : start + length]
    if len(data) != length:
        raise _IncompleteBody(f"{length}바이트를 요청했지만 {len(data)}바이트만 왔습니다")
    return data


async def request_text(
    client: httpx.AsyncClient,
    url: str,
    *,
    config: Config,
    context: RequestContext | None = None,
) -> str:
    """URL 내용을 텍스트로 받아온다 (매니페스트용)."""
    raw = await request_bytes(client, url, config=config, context=context)
    return raw.decode("utf-8", errors="replace")


def describe_exception(exc: BaseException) -> str:
    """예외를 사람이 읽을 수 있게 만든다.

    httpx 의 전송 계층 예외는 메시지가 비어 있는 경우가 많다(예: ReadError).
    그럴 때는 원인 예외까지 따라가 무슨 일이 있었는지 보여준다.
    """
    name = type(exc).__name__
    text = str(exc).strip()
    if text:
        return f"{name}: {text}"

    cause = exc.__cause__ or exc.__context__
    if cause is not None:
        cause_text = str(cause).strip()
        if cause_text:
            return f"{name} (원인: {type(cause).__name__}: {cause_text})"
        return f"{name} (원인: {type(cause).__name__})"

    return f"{name} (서버가 응답 없이 연결을 끊었습니다)"


def status_hint(status: int) -> str:
    if status in (401, 403):
        return (
            "접근이 거부되었습니다. 로그인이 필요하거나 Referer/쿠키가 "
            "만료되었을 수 있습니다."
        )
    if status == 404:
        return "주소가 만료되었을 수 있습니다. 페이지를 다시 탐지해 보세요."
    if status == 410:
        return "서버가 이 자원을 더 이상 제공하지 않습니다."
    return "서버가 요청을 거부했습니다."
