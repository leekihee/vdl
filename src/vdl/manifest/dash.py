"""DASH(MPD) 매니페스트 파싱.

화질별 조각 주소는 dash_segments.py 가 만든다. HLS 와 달리 MPD 한 번만 받으면 세그먼트 목록까지 전부 만들 수 있으므로
여기서 Segment 까지 완성해 돌려준다. 여러 구간(Period)으로 나뉜 영상은
같은 화질끼리 이어 하나로 만든다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Callable, Iterator
from urllib.parse import urljoin

from lxml import etree

from ..errors import DrmProtectedError, ManifestError
from ..models import AudioTrack, Segment, SubtitleTrack, Variant
from .dash_segments import (
    RepresentationScope,
    build_segments,
    children,
    first_child,
    local_name,
    reindex,
)

_DURATION_RE = re.compile(
    r"^P(?:(?P<years>[\d.]+)Y)?(?:(?P<months>[\d.]+)M)?(?:(?P<days>[\d.]+)D)?"
    r"(?:T(?:(?P<hours>[\d.]+)H)?(?:(?P<minutes>[\d.]+)M)?(?:(?P<seconds>[\d.]+)S)?)?$"
)

# 외부에서 받은 문서이므로 외부 엔티티를 해석하지 않는다
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True)


@dataclass(frozen=True, slots=True)
class DashStream:
    """하나의 Representation 과 그로부터 만들어진 세그먼트 목록."""

    representation_id: str
    segments: tuple[Segment, ...]
    variant: Variant | None = None
    audio: AudioTrack | None = None


@dataclass(frozen=True, slots=True)
class DashParseResult:
    """MPD 파싱 결과."""

    video: tuple[DashStream, ...]
    audio: tuple[DashStream, ...]
    duration: float | None
    is_live: bool
    subtitles: tuple[SubtitleTrack, ...] = ()


def parse_iso8601_duration(raw: str | None) -> float | None:
    """ISO-8601 기간 문자열(PT0H10M30.5S 등)을 초 단위로 바꾼다."""
    if raw is None:
        return None
    match = _DURATION_RE.match(raw.strip())
    if not match or not any(match.groupdict().values()):
        raise ManifestError(f"기간 형식을 해석할 수 없습니다: {raw!r}")
    parts = {k: float(v) for k, v in match.groupdict().items() if v is not None}
    return (
        parts.get("years", 0.0) * 31_536_000
        + parts.get("months", 0.0) * 2_592_000
        + parts.get("days", 0.0) * 86_400
        + parts.get("hours", 0.0) * 3_600
        + parts.get("minutes", 0.0) * 60
        + parts.get("seconds", 0.0)
    )


def _descendants(element, name: str) -> list:
    return [c for c in element.iter() if local_name(c.tag) == name]


def _resolve_base(element, parent_base: str) -> str:
    """해당 레벨의 BaseURL 을 부모 base 에 이어붙인다."""
    base_url_el = first_child(element, "BaseURL")
    if base_url_el is None or not (base_url_el.text or "").strip():
        return parent_base
    return urljoin(parent_base, base_url_el.text.strip())


def _assert_no_drm(element) -> None:
    """ContentProtection 이 있으면 DRM 으로 보고 거부한다."""
    for node in _descendants(element, "ContentProtection"):
        scheme = node.get("schemeIdUri", "")
        # mp4protection 은 암호화 방식 표시일 뿐이라 단독으로는 DRM 으로 단정하지 않는다
        if "mp4protection" in scheme.lower():
            continue
        label = node.get("value") or scheme
        raise DrmProtectedError(
            f"DRM 으로 보호된 DASH 스트림입니다 ({label}).",
            hint="vdl 은 DRM 우회를 수행하지 않습니다.",
        )


def _parse_frame_rate(raw: str | None) -> float | None:
    if not raw:
        return None
    if "/" in raw:
        num, _, den = raw.partition("/")
        try:
            denominator = float(den)
            return float(num) / denominator if denominator else None
        except ValueError:
            return None
    try:
        return float(raw)
    except ValueError:
        return None


def _classify(rep, adaptation) -> str:
    """'video' / 'audio' / 'text' / 'other' 판정."""
    mime = (rep.get("mimeType") or adaptation.get("mimeType") or "").lower()
    declared = (adaptation.get("contentType") or mime.partition("/")[0]).lower()
    codecs = (rep.get("codecs") or adaptation.get("codecs") or "").lower()

    if codecs.startswith(("stpp", "wvtt")) or mime == "application/ttml+xml":
        return "text"
    if declared in {"video", "audio", "text"}:
        return declared
    if declared in {"", "application"}:
        # 종류가 적혀 있지 않으면 해상도 유무로 판단한다
        return "video" if rep.get("height") or adaptation.get("height") else "audio"
    return "other"


def _period_durations(periods: list, total: float | None) -> list[float | None]:
    """구간별 길이. 적혀 있지 않으면 다음 구간 시작이나 전체 끝에서 계산한다."""
    explicit = [parse_iso8601_duration(p.get("duration")) for p in periods]
    starts: list[float | None] = []
    cursor: float | None = 0.0
    for period, length in zip(periods, explicit):
        given = parse_iso8601_duration(period.get("start")) if period.get("start") else None
        begin = given if given is not None else cursor
        starts.append(begin)
        cursor = begin + length if begin is not None and length is not None else None

    out: list[float | None] = []
    for i, length in enumerate(explicit):
        end = starts[i + 1] if i + 1 < len(periods) else total
        begin = starts[i]
        if length is None and begin is not None and end is not None:
            length = end - begin
        out.append(length)
    return out


def _variant(rep, adaptation, url: str, bandwidth: int | None) -> Variant:
    width = rep.get("width") or adaptation.get("width")
    height = rep.get("height") or adaptation.get("height")
    return Variant(
        url=url,
        bandwidth=bandwidth,
        width=int(width) if width else None,
        height=int(height) if height else None,
        codecs=rep.get("codecs") or adaptation.get("codecs"),
        frame_rate=_parse_frame_rate(
            rep.get("frameRate") or adaptation.get("frameRate")
        ),
        mime_type=rep.get("mimeType") or adaptation.get("mimeType"),
    )


@dataclass(frozen=True, slots=True)
class _Found:
    """한 구간에서 찾은 스트림 하나."""

    kind: str
    stream: DashStream
    subtitle: SubtitleTrack | None = None


def _period_streams(period, base: str, duration: float | None) -> Iterator[_Found]:
    period_base = _resolve_base(period, base)
    for adaptation in children(period, "AdaptationSet"):
        set_base = _resolve_base(adaptation, period_base)
        found = [
            _read_representation(period, adaptation, rep, set_base, duration)
            for rep in children(adaptation, "Representation")
        ]
        # 언어가 같으면 앞에 오는 것이 선택되므로 음질이 좋은 순으로 둔다
        usable = [f for f in found if f is not None]
        yield from sorted(usable, key=lambda f: -_bandwidth_of(f))


def _bandwidth_of(found: _Found) -> int:
    variant = found.stream.variant
    return (variant.bandwidth or 0) if variant else 0


def _read_representation(
    period, adaptation, rep, set_base: str, duration: float | None
) -> _Found | None:
    kind = _classify(rep, adaptation)
    if kind == "other":
        return None

    rep_id = rep.get("id") or ""
    raw_bandwidth = rep.get("bandwidth")
    bandwidth = int(raw_bandwidth) if raw_bandwidth else None
    segments = build_segments(
        RepresentationScope(
            levels=(period, adaptation, rep),
            base=_resolve_base(rep, set_base),
            rep_id=rep_id,
            bandwidth=bandwidth,
            duration=duration,
            has_own_file=any(
                first_child(e, "BaseURL") is not None for e in (adaptation, rep)
            ),
        )
    )
    if not segments:
        return None

    url, language = segments[0].url, adaptation.get("lang")
    variant = _variant(rep, adaptation, url, bandwidth)
    if kind == "text":
        track = SubtitleTrack(url=url, language=language, segments=segments)
        return _Found(kind, DashStream(rep_id, segments, variant), track)
    audio = None
    if kind == "audio":
        audio = AudioTrack(
            url=url,
            group_id=adaptation.get("id"),
            language=language,
            name=language,
            is_default=True,
        )
    return _Found(kind, DashStream(rep_id, segments, variant, audio))


def _closeness(first: DashStream) -> Callable[[DashStream], tuple]:
    """앞 구간의 스트림과 얼마나 비슷한지. 작을수록 가깝다."""
    want = first.variant

    def key(other: DashStream) -> tuple:
        have = other.variant
        same_language = (
            first.audio is None
            or other.audio is None
            or first.audio.language == other.audio.language
        )
        return (
            not same_language,
            abs((have.height or 0) - (want.height or 0)),
            other.representation_id != first.representation_id,
            abs((have.bandwidth or 0) - (want.bandwidth or 0)),
        )

    return key


def _join_periods(per_period: list[list[DashStream]]) -> tuple[DashStream, ...]:
    """구간마다 가장 비슷한 화질을 골라 하나로 잇는다."""
    filled = [streams for streams in per_period if streams]
    if not filled:
        return ()
    joined: list[DashStream] = []
    for stream in filled[0]:
        pieces = list(stream.segments)
        for others in filled[1:]:
            pieces.extend(min(others, key=_closeness(stream)).segments)
        joined.append(replace(stream, segments=reindex(pieces)))
    return tuple(joined)


def parse_mpd(content: str, base_url: str) -> DashParseResult:
    """MPD 문서에서 비디오/오디오 스트림 목록을 뽑는다."""
    try:
        root = etree.fromstring(content.encode("utf-8"), _PARSER)
    except etree.XMLSyntaxError as exc:
        raise ManifestError("MPD 를 XML 로 해석할 수 없습니다.", hint=str(exc)) from exc

    if local_name(root.tag) != "MPD":
        raise ManifestError(f"최상위 요소가 MPD 가 아닙니다: {local_name(root.tag)}")

    _assert_no_drm(root)

    duration = parse_iso8601_duration(root.get("mediaPresentationDuration"))
    base = _resolve_base(root, base_url)
    periods = children(root, "Period")
    lengths = _period_durations(periods, duration)
    found = [
        list(_period_streams(period, base, length))
        for period, length in zip(periods, lengths)
    ]

    def of_kind(kind: str) -> tuple[DashStream, ...]:
        return _join_periods([[f.stream for f in p if f.kind == kind] for p in found])

    video, audio = of_kind("video"), of_kind("audio")
    if not video and not audio:
        raise ManifestError(
            "MPD 에서 재생 가능한 스트림을 찾지 못했습니다.",
            hint="Period/AdaptationSet/Representation 구성을 확인하세요.",
        )

    if duration is None and lengths and all(x is not None for x in lengths):
        duration = sum(x for x in lengths if x is not None)
    # 자막은 시각을 이어 맞출 수 없어 구간이 하나일 때만 쓴다
    subtitles = [f.subtitle for f in found[0] if f.subtitle] if len(found) == 1 else []
    return DashParseResult(
        video=video,
        audio=audio,
        duration=duration,
        is_live=(root.get("type") or "static").lower() == "dynamic",
        subtitles=tuple(subtitles),
    )
