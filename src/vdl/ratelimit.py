"""전체 다운로드 속도 제한.

수도꼭지 하나를 여러 작업이 나눠 쓰는 것과 같다. 동시에 몇 개를 받든
합친 속도가 설정값을 넘지 않는다.
"""

from __future__ import annotations

import asyncio
import time


class RateLimiter:
    """바이트 단위 제한기. rate 가 None 이면 제한하지 않는다."""

    def __init__(self, rate: float | None = None) -> None:
        self.rate = rate
        self._next_free = 0.0

    async def consume(self, amount: int) -> None:
        """amount 바이트를 받은 만큼 기다린다."""
        if not self.rate or amount <= 0:
            return
        now = time.monotonic()
        # 단일 이벤트 루프에서만 쓰므로 예약 갱신에 잠금이 필요 없다
        start = max(now, self._next_free)
        self._next_free = start + amount / self.rate
        delay = self._next_free - now
        if delay > 0:
            await asyncio.sleep(delay)


# 동시에 도는 작업들이 하나의 제한을 공유한다
SHARED = RateLimiter()
