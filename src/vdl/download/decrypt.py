"""HLS AES-128 복호화.

표준 HLS(EXT-X-KEY METHOD=AES-128, KEYFORMAT=identity)만 다룬다.
키가 평문 URL 로 공개 제공되는 경우이며 DRM 이 아니다.
Widevine 등 DRM 은 매니페스트 파싱 단계에서 이미 거부된다.
"""

from __future__ import annotations

import asyncio

import httpx
from Crypto.Cipher import AES

from ..config import Config
from ..errors import DecryptionError, DownloadError
from ..http_client import request_bytes
from ..models import RequestContext, Segment

_BLOCK = AES.block_size  # 16


def derive_iv(segment: Segment) -> bytes:
    """세그먼트의 초기화 벡터를 구한다.

    EXT-X-KEY 에 IV 가 명시되면 그 값을, 없으면 미디어 일련번호를
    128비트 빅엔디언으로 쓴다 (RFC 8216 §5.2).
    """
    if segment.key is None:
        raise DecryptionError(
            f"암호화되지 않은 세그먼트에 IV 를 요청했습니다 (index={segment.index})."
        )
    if segment.key.iv is not None:
        return segment.key.iv

    sequence = (
        segment.media_sequence if segment.media_sequence is not None else segment.index
    )
    return int(sequence).to_bytes(16, "big")


def _unpad(data: bytes) -> bytes:
    """PKCS#7 패딩을 제거한다."""
    pad_length = data[-1]
    if pad_length < 1 or pad_length > _BLOCK or pad_length > len(data):
        raise DecryptionError(
            "복호화 결과의 패딩이 올바르지 않습니다.",
            hint="키가 잘못되었거나 세그먼트가 손상되었을 수 있습니다.",
        )
    if data[-pad_length:] != bytes([pad_length]) * pad_length:
        raise DecryptionError(
            "복호화 결과의 패딩이 올바르지 않습니다.",
            hint="키가 잘못되었거나 세그먼트가 손상되었을 수 있습니다.",
        )
    return data[:-pad_length]


def decrypt_segment(data: bytes, key: bytes, iv: bytes) -> bytes:
    """AES-128-CBC 로 세그먼트를 복호화한다."""
    if len(key) != 16:
        raise DecryptionError(f"AES-128 키는 16바이트여야 합니다 (받은 값: {len(key)}).")
    if len(iv) != 16:
        raise DecryptionError(f"IV 는 16바이트여야 합니다 (받은 값: {len(iv)}).")
    if not data:
        raise DecryptionError("복호화할 데이터가 비어 있습니다.")
    if len(data) % _BLOCK != 0:
        raise DecryptionError(
            f"암호문 길이가 블록 크기의 배수가 아닙니다 ({len(data)}바이트).",
            hint="세그먼트를 일부만 받았을 수 있습니다.",
        )

    try:
        plain = AES.new(key, AES.MODE_CBC, iv).decrypt(data)
    except ValueError as exc:
        raise DecryptionError(f"복호화에 실패했습니다: {exc}") from exc

    return _unpad(plain)


class KeyCache:
    """복호화 키를 URI 단위로 한 번만 받아 재사용한다.

    플레이리스트 전체가 같은 키를 쓰는 경우가 대부분이라, 캐시가 없으면
    세그먼트 수만큼 키를 다시 받게 된다.
    """

    def __init__(self, client: httpx.AsyncClient, config: Config) -> None:
        self._client = client
        self._config = config
        self._keys: dict[str, bytes] = {}
        self._lock = asyncio.Lock()

    async def get(self, uri: str, context: RequestContext | None = None) -> bytes:
        """키를 가져온다. 이미 받은 적 있으면 캐시에서 준다."""
        cached = self._keys.get(uri)
        if cached is not None:
            return cached

        async with self._lock:
            # 잠금을 기다리는 동안 다른 작업이 받아놨을 수 있다
            cached = self._keys.get(uri)
            if cached is not None:
                return cached

            try:
                raw = await request_bytes(
                    self._client, uri, config=self._config, context=context
                )
            except DownloadError as exc:
                raise DecryptionError(
                    f"복호화 키를 받지 못했습니다: {uri}", hint=str(exc)
                ) from exc

            if len(raw) != 16:
                raise DecryptionError(
                    f"복호화 키 길이가 16바이트가 아닙니다 ({len(raw)}바이트): {uri}"
                )

            self._keys[uri] = raw
            return raw

    async def decrypt(
        self, segment: Segment, data: bytes, context: RequestContext | None = None
    ) -> bytes:
        """세그먼트가 암호화되어 있으면 복호화하고, 아니면 그대로 돌려준다."""
        if segment.key is None or not segment.key.uri:
            return data
        key = await self.get(segment.key.uri, context)
        return decrypt_segment(data, key, derive_iv(segment))
