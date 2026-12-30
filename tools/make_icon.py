"""바탕화면 바로가기용 아이콘(.ico) 생성기.

외부 라이브러리 없이 ICO 파일을 직접 쓴다. 모서리가 둥근 사각형 배경에
아래로 향하는 화살표와 받침선을 그린 단순한 도형이다.

    python tools/make_icon.py assets/vdl.ico
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

# 크기별로 넣어두면 윈도우가 상황에 맞는 것을 고른다
SIZES = (16, 24, 32, 48, 64, 128)

# 화면에서 잘 보이는 진한 남색 배경 + 흰 도형
BACKGROUND = (37, 52, 74)       # RGB
FOREGROUND = (255, 255, 255)
ACCENT = (86, 156, 214)

SUPERSAMPLE = 4  # 계단 현상을 줄이기 위한 배율


def _rounded_rect(x: float, y: float, radius: float) -> bool:
    """0~1 좌표계에서 모서리가 둥근 사각형 내부인지."""
    left = right = radius
    if x < left and y < radius:
        return (x - radius) ** 2 + (y - radius) ** 2 <= radius**2
    if x > 1 - right and y < radius:
        return (x - (1 - radius)) ** 2 + (y - radius) ** 2 <= radius**2
    if x < left and y > 1 - radius:
        return (x - radius) ** 2 + (y - (1 - radius)) ** 2 <= radius**2
    if x > 1 - right and y > 1 - radius:
        return (x - (1 - radius)) ** 2 + (y - (1 - radius)) ** 2 <= radius**2
    return True


def _in_arrow(x: float, y: float) -> bool:
    """아래를 향하는 화살표(몸통 + 머리) 내부인지."""
    # 몸통
    if 0.435 <= x <= 0.565 and 0.20 <= y <= 0.50:
        return True
    # 머리: 위쪽이 넓고 아래로 모이는 삼각형
    if 0.46 <= y <= 0.72:
        progress = (y - 0.46) / (0.72 - 0.46)
        half = 0.22 * (1.0 - progress)
        return abs(x - 0.5) <= half
    return False


def _in_base(x: float, y: float) -> bool:
    """화살표 아래 받침선 내부인지."""
    return 0.25 <= x <= 0.75 and 0.79 <= y <= 0.87


def _sample(x: float, y: float) -> tuple[int, int, int, int] | None:
    """해당 지점의 색. 배경 밖이면 None."""
    if not _rounded_rect(x, y, 0.22):
        return None
    if _in_arrow(x, y):
        return (*FOREGROUND, 255)
    if _in_base(x, y):
        return (*ACCENT, 255)
    return (*BACKGROUND, 255)


def render(size: int) -> bytes:
    """BGRA 픽셀 데이터를 아래에서 위로 쌓은 순서로 만든다 (BMP 규칙)."""
    rows: list[bytes] = []
    step = 1.0 / (size * SUPERSAMPLE)

    for py in range(size):
        row = bytearray()
        for px in range(size):
            r_sum = g_sum = b_sum = a_sum = 0
            for sy in range(SUPERSAMPLE):
                for sx in range(SUPERSAMPLE):
                    x = (px * SUPERSAMPLE + sx + 0.5) * step
                    y = (py * SUPERSAMPLE + sy + 0.5) * step
                    sample = _sample(x, y)
                    if sample is None:
                        continue
                    r_sum += sample[0]
                    g_sum += sample[1]
                    b_sum += sample[2]
                    a_sum += sample[3]

            total = SUPERSAMPLE * SUPERSAMPLE
            alpha = a_sum // total
            if alpha == 0:
                row += b"\x00\x00\x00\x00"
                continue
            # 투명도를 고려해 색을 평균낸다
            covered = max(1, a_sum // 255)
            row += bytes(
                (b_sum // covered, g_sum // covered, r_sum // covered, alpha)
            )
        rows.append(bytes(row))

    # BMP 는 아래쪽 행이 먼저 온다
    return b"".join(reversed(rows))


def _and_mask(size: int) -> bytes:
    """32비트 아이콘은 알파를 쓰므로 AND 마스크는 전부 0으로 둔다."""
    row_bytes = ((size + 31) // 32) * 4
    return b"\x00" * (row_bytes * size)


def build_ico(sizes=SIZES) -> bytes:
    images: list[bytes] = []
    for size in sizes:
        header = struct.pack(
            "<IiiHHIIiiII",
            40,          # biSize
            size,        # biWidth
            size * 2,    # biHeight (XOR + AND)
            1,           # biPlanes
            32,          # biBitCount
            0,           # biCompression
            0,           # biSizeImage
            0, 0, 0, 0,  # 해상도/색상 정보는 쓰지 않는다
        )
        images.append(header + render(size) + _and_mask(size))

    out = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
    offset = 6 + 16 * len(sizes)
    for size, data in zip(sizes, images):
        out += struct.pack(
            "<BBBBHHII",
            size if size < 256 else 0,
            size if size < 256 else 0,
            0, 0, 1, 32,
            len(data),
            offset,
        )
        offset += len(data)

    for data in images:
        out += data
    return bytes(out)


def main() -> int:
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "assets/vdl.ico")
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = build_ico()
    target.write_bytes(payload)
    print(f"{target} 생성 완료 ({len(payload):,} 바이트, 크기 {SIZES})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
