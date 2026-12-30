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
from typing import AsyncIterator, Mapping

import httpx

from .config import Config
from .errors import DownloadError
from .models import RequestContext

_RETRY_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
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


def _backoff_delay(attempt: int) -> float:
    """지수 백오프 + 지터. 동시에 재시도가 몰리는 것을 막는다."""
    base = min(_MAX_BACKOFF, 0.5 * (2**attempt))
    return base * (0.5 + random.random() * 0.5)


@asynccontextmanager
async def open_client(config: Config) -> AsyncIterator[httpx.AsyncClient]:
    """설정에 맞춘 AsyncClient 를 연다."""
    enable_system_trust()

    limits = httpx.Limits(
        max_connections=max(config.concurrency * 2, 16),
        max_keepalive_connections=max(config.concurrency, 8),
        # 서버가 조용히 끊은 연결을 풀에 오래 두지 않는다. 그런 연결을 꺼내 쓰면
        # 빈 메시지의 ReadError 가 나는데, 원인을 알기 어려워 재시도만 반복된다.
        keepalive_expiry=5.0,
    )
    # 연결 수립 단계의 일시적 실패는 전송 계층에서 먼저 흡수한다.
    # 응용 계층 재시도(request_bytes)보다 훨씬 빠르게 복구된다.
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
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """기본 헤더 + 탐지 시점 헤더 + 추가 헤더를 합친다."""
    headers = dict(config.base_headers)
    if context:
        headers.update(context.merged())
    if extra:
        headers.update({k.lower(): v for k, v in extra.items()})
    return headers


async def request_bytes(
    client: httpx.AsyncClient,
    url: str,
    *,
    config: Config,
    context: RequestContext | None = None,
    byte_range: tuple[int, int] | None = None,
) -> bytes:
    """재시도를 포함해 URL 내용을 바이트로 받아온다."""
    headers = build_headers(config, context)
    if byte_range:
        start, length = byte_range
        headers["range"] = f"bytes={start}-{start + length - 1}"

    last_error: str = "알 수 없는 오류"

    for attempt in range(config.retries + 1):
        try:
            response = await client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            last_error = _describe_exception(exc)
        else:
            if response.status_code < 400:
                return response.content

            last_error = f"HTTP {response.status_code}"
            if response.status_code not in _RETRY_STATUS:
                raise DownloadError(
                    f"요청이 거부되었습니다 ({last_error}): {url}",
                    hint=_status_hint(response.status_code),
                )

        if attempt < config.retries:
            await asyncio.sleep(_backoff_delay(attempt))

    raise DownloadError(
        f"{config.retries + 1}번 시도했지만 실패했습니다 ({last_error}): {url}",
        hint="네트워크 상태를 확인하거나 --retries 를 늘려보세요.",
    )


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


def _describe_exception(exc: BaseException) -> str:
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


def _status_hint(status: int) -> str:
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
