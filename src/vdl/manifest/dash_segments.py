"""DASH 세그먼트 주소 만들기.

MPD 가 조각을 가리키는 방법은 세 가지다.

  SegmentTemplate  번호/시각을 채워 넣는 주소 틀 (duration 또는 timeline)
  SegmentList      조각 주소를 하나하나 나열
  SegmentBase      파일 하나가 통째로 한 화질 (BaseURL 만 있는 경우 포함)

Period > AdaptationSet > Representation 순으로 속성을 물려받으며,
안쪽에 적힌 값이 이긴다.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from typing import Iterable, Sequence
from urllib.parse import urljoin

from ..errors import ManifestError
from ..models import Segment

_TEMPLATE_RE = re.compile(r"\$(\$|\w+)(%0\d+[du])?\$")
_RANGE_RE = re.compile(r"^(\d+)-(\d+)$")
_SEGMENT_CAP = 200_000


def local_name(tag: object) -> str:
    """네임스페이스를 제거한 태그 이름."""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def children(element, name: str) -> list:
    """네임스페이스와 무관하게 직계 자식을 이름으로 찾는다."""
    return [c for c in element if local_name(c.tag) == name]


def first_child(element, name: str):
    found = children(element, name)
    return found[0] if found else None


@dataclass(frozen=True, slots=True)
class RepresentationScope:
    """세그먼트를 만들 때 필요한 주변 정보."""

    levels: tuple  # 바깥(Period)에서 안쪽(Representation) 순
    base: str
    rep_id: str
    bandwidth: int | None
    duration: float | None
    has_own_file: bool  # Representation/AdaptationSet 에 BaseURL 이 있는가


class _Inherited:
    """여러 단계에 흩어진 같은 이름의 요소를 하나처럼 읽는다."""

    def __init__(self, levels: Sequence, name: str) -> None:
        found = [first_child(level, name) for level in levels]
        self._innermost_first = [e for e in reversed(found) if e is not None]

    def __bool__(self) -> bool:
        return bool(self._innermost_first)

    def get(self, attribute: str, default: str | None = None) -> str | None:
        for element in self._innermost_first:
            value = element.get(attribute)
            if value is not None:
                return value
        return default

    def child(self, name: str):
        for element in self._innermost_first:
            found = first_child(element, name)
            if found is not None:
                return found
        return None

    def children(self, name: str) -> list:
        for element in self._innermost_first:
            found = children(element, name)
            if found:
                return found
        return []


def build_segments(scope: RepresentationScope) -> tuple[Segment, ...]:
    """이 화질의 조각 목록. 가리키는 방법을 알 수 없으면 빈 목록."""
    template = _Inherited(scope.levels, "SegmentTemplate")
    if template:
        return reindex(_from_template(template, scope))
    listing = _Inherited(scope.levels, "SegmentList")
    if listing:
        return reindex(_from_list(listing, scope))
    if scope.has_own_file:
        return (Segment(index=0, url=scope.base, is_init=True),)
    return ()


def reindex(segments: Iterable[Segment]) -> tuple[Segment, ...]:
    return tuple(replace(s, index=i) for i, s in enumerate(segments))


def _timescale(source: _Inherited) -> float:
    value = float(source.get("timescale", "1") or 1)
    if value <= 0:
        raise ManifestError("DASH timescale 이 유효하지 않습니다.")
    return value


# ----------------------------------------------------------------------
# SegmentTemplate
# ----------------------------------------------------------------------


def _fill(
    template: str,
    scope: RepresentationScope,
    *,
    number: int | None = None,
    time: int | None = None,
) -> str:
    """SegmentTemplate 의 치환 변수를 실제 값으로 바꾼다."""
    values: dict[str, object] = {
        "RepresentationID": scope.rep_id,
        "Bandwidth": scope.bandwidth or 0,
        "Number": number,
        "Time": time,
    }

    def _replace(match: re.Match[str]) -> str:
        name, fmt = match.group(1), match.group(2)
        if name == "$":
            return "$"
        value = values.get(name)
        if value is None:
            raise ManifestError(f"SegmentTemplate 의 {name} 변수를 채울 수 없습니다.")
        return ("%" + fmt[1:]) % value if fmt else str(value)

    return urljoin(scope.base, _TEMPLATE_RE.sub(_replace, template))


def _from_template(
    template: _Inherited, scope: RepresentationScope
) -> list[Segment]:
    media = template.get("media")
    if not media:
        raise ManifestError("SegmentTemplate 에 media 속성이 없습니다.")

    timescale = _timescale(template)
    start_number = int(template.get("startNumber", "1") or 1)
    segments: list[Segment] = []

    init = template.get("initialization")
    if init:
        segments.append(Segment(index=0, url=_fill(init, scope), is_init=True))

    timeline = template.child("SegmentTimeline")
    if timeline is not None:
        offset = int(template.get("presentationTimeOffset", "0") or 0)
        end = offset + scope.duration * timescale if scope.duration else None
        entries = _expand_timeline(timeline, end)
    else:
        entries = _fixed_entries(template, scope, timescale)

    for position, (start, ticks) in enumerate(entries):
        url = _fill(media, scope, number=start_number + position, time=start)
        segments.append(Segment(index=0, url=url, duration=ticks / timescale))
    return segments


def _fixed_entries(
    template: _Inherited, scope: RepresentationScope, timescale: float
) -> list[tuple[int, float]]:
    """duration 방식: 전체 길이를 조각 길이로 나눈다."""
    raw = template.get("duration")
    if not raw:
        raise ManifestError(
            "SegmentTemplate 에 duration 도 SegmentTimeline 도 없습니다.",
            hint="지원하지 않는 DASH 구성입니다.",
        )
    ticks = float(raw)
    if ticks <= 0:
        raise ManifestError("SegmentTemplate 의 duration 이 유효하지 않습니다.")
    if scope.duration is None:
        raise ManifestError(
            "전체 재생 시간을 알 수 없어 세그먼트 개수를 계산할 수 없습니다.",
            hint="DASH 라이브 스트림은 아직 지원하지 않습니다.",
        )
    # 부동소수 오차로 없는 조각이 하나 더 생기지 않게 살짝 깎는다
    count = math.ceil(scope.duration * timescale / ticks - 1e-6)
    _check_cap(count)
    return [(int(i * ticks), ticks) for i in range(count)]


def _expand_timeline(timeline, end: float | None) -> list[tuple[int, int]]:
    """SegmentTimeline 을 (시작시각, 지속시간) 목록으로 펼친다."""
    rows = children(timeline, "S")
    entries: list[tuple[int, int]] = []
    current = 0
    for position, row in enumerate(rows):
        current = int(row.get("t") or current)
        duration = int(row.get("d", "0"))
        if duration <= 0:
            raise ManifestError("SegmentTimeline 의 S 지속시간이 유효하지 않습니다.")
        count = int(row.get("r", "0")) + 1
        if count <= 0:  # r=-1: 다음 S 나 구간 끝까지 반복
            following = rows[position + 1].get("t") if position + 1 < len(rows) else None
            limit = float(following) if following is not None else end
            if limit is None:
                raise ManifestError("끝을 알 수 없는 SegmentTimeline 입니다.")
            count = math.ceil((limit - current) / duration - 1e-6)
        _check_cap(len(entries) + count)
        for _ in range(count):
            entries.append((current, duration))
            current += duration
    if not entries:
        raise ManifestError("SegmentTimeline 에 S 항목이 없습니다.")
    return entries


def _check_cap(count: int) -> None:
    if count > _SEGMENT_CAP:
        raise ManifestError("세그먼트 수가 처리 한도를 넘었습니다.")


# ----------------------------------------------------------------------
# SegmentList
# ----------------------------------------------------------------------


def _byte_range(raw: str | None) -> tuple[int, int] | None:
    """'first-last' 를 (start, length) 로 바꾼다."""
    if not raw:
        return None
    match = _RANGE_RE.match(raw.strip())
    if not match:
        raise ManifestError(f"DASH 바이트 범위를 해석할 수 없습니다: {raw!r}")
    first, last = int(match[1]), int(match[2])
    return first, last - first + 1


def _from_list(listing: _Inherited, scope: RepresentationScope) -> list[Segment]:
    segments: list[Segment] = []
    init = listing.child("Initialization")
    if init is not None:
        segments.append(
            Segment(
                index=0,
                url=urljoin(scope.base, init.get("sourceURL") or ""),
                byte_range=_byte_range(init.get("range")),
                is_init=True,
            )
        )
    seconds = float(listing.get("duration", "0") or 0) / _timescale(listing)
    for item in listing.children("SegmentURL"):
        segments.append(
            Segment(
                index=0,
                url=urljoin(scope.base, item.get("media") or ""),
                duration=seconds,
                byte_range=_byte_range(item.get("mediaRange")),
            )
        )
    if not listing.children("SegmentURL"):
        raise ManifestError("SegmentList 에 SegmentURL 이 없습니다.")
    return segments
