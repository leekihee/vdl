"""화질(variant)과 오디오 트랙 선택 규칙.

I/O 없는 순수 함수만 둔다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from ..errors import VariantSelectionError
from ..models import AudioTrack, Variant

_HEIGHT_SPEC_RE = re.compile(r"^(\d{2,5})p?$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class VariantRow:
    """화면에 보여줄 화질 목록 한 줄."""

    index: int
    resolution: str
    bitrate: str
    codecs: str
    fps: str
    variant: Variant


def _format_bitrate(bandwidth: int | None) -> str:
    if not bandwidth:
        return "-"
    if bandwidth >= 1_000_000:
        return f"{bandwidth / 1_000_000:.1f} Mbps"
    return f"{bandwidth // 1000} kbps"


def _sorted_desc(variants: Sequence[Variant]) -> list[Variant]:
    return sorted(variants, key=lambda v: v.sort_key, reverse=True)


_VIDEO_CODECS = ("avc", "hvc", "hev", "vp8", "vp9", "vp09", "av01", "dvh", "mp4v")


def is_audio_only(variant: Variant) -> bool:
    """코덱 목록에 영상 코덱이 없으면 소리만 든 선택지다."""
    if variant.height or not variant.codecs:
        return False
    codecs = [c.strip().lower() for c in variant.codecs.split(",")]
    return not any(c.startswith(_VIDEO_CODECS) for c in codecs)


def select_variant(variants: Sequence[Variant], spec: str | None = None) -> Variant:
    """spec 에 맞는 화질 하나를 고른다.

    spec: "best"(기본) / "worst" / "720p" / "720"
    요청한 해상도가 없으면 그 이하 중 가장 높은 것, 그것도 없으면 가장 낮은 것.
    소리만 든 선택지는 영상이 하나도 없을 때만 고른다.
    """
    if not variants:
        raise VariantSelectionError(
            "선택할 수 있는 화질이 없습니다.",
            hint="매니페스트가 비어 있거나 파싱에 실패했습니다.",
        )

    # 영상이 있는데 낮은 화질을 골랐다고 화면이 사라지면 안 된다
    with_picture = [v for v in variants if not is_audio_only(v)]
    ordered = _sorted_desc(with_picture or variants)
    normalized = (spec or "best").strip().lower()

    if normalized in {"best", "highest", "max"}:
        return ordered[0]
    if normalized in {"worst", "lowest", "min"}:
        return ordered[-1]

    match = _HEIGHT_SPEC_RE.match(normalized)
    if not match:
        raise VariantSelectionError(
            f"화질 지정값을 해석할 수 없습니다: {spec!r}",
            hint="best, worst 또는 720p 같은 형식을 쓰세요.",
        )

    target = int(match.group(1))
    exact = [v for v in ordered if v.height == target]
    if exact:
        return exact[0]

    at_or_below = [v for v in ordered if (v.height or 0) <= target]
    if at_or_below:
        return at_or_below[0]

    return ordered[-1]


def select_audio_track(
    tracks: Sequence[AudioTrack],
    variant: Variant | None = None,
    language: str | None = None,
) -> AudioTrack | None:
    """변형에 맞는 오디오 트랙을 고른다. 트랙이 없으면 None.

    우선순위: 그룹 일치 -> 요청 언어 일치 -> DEFAULT=YES -> 첫 번째.
    """
    if not tracks:
        return None

    candidates = list(tracks)
    group = variant.audio_group if variant else None
    if group:
        in_group = [t for t in candidates if t.group_id == group]
        if in_group:
            candidates = in_group

    if language:
        wanted = language.strip().lower()
        matched = [t for t in candidates if (t.language or "").lower() == wanted]
        if matched:
            return matched[0]

    for track in candidates:
        if track.is_default:
            return track

    return candidates[0]


def describe_variants(variants: Sequence[Variant]) -> tuple[VariantRow, ...]:
    """사용자에게 보여줄 화질 목록을 고화질 순으로 만든다."""
    rows: list[VariantRow] = []
    for position, variant in enumerate(_sorted_desc(variants), start=1):
        rows.append(
            VariantRow(
                index=position,
                resolution=variant.resolution_label,
                bitrate=_format_bitrate(variant.bandwidth),
                codecs=variant.codecs or "-",
                fps=f"{variant.frame_rate:.3g}" if variant.frame_rate else "-",
                variant=variant,
            )
        )
    return tuple(rows)
