"""DASH(MPD) 매니페스트 파싱.

SegmentTemplate 의 duration 방식과 SegmentTimeline 방식을 모두 지원한다.
HLS 와 달리 MPD 한 번만 받으면 세그먼트 목록까지 전부 만들 수 있으므로
여기서 Segment 까지 완성해 돌려준다.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from urllib.parse import urljoin

from lxml import etree

from ..errors import DrmProtectedError, ManifestError
from ..models import AudioTrack, Segment, Variant

_DURATION_RE = re.compile(
    r"^P(?:(?P<years>[\d.]+)Y)?(?:(?P<months>[\d.]+)M)?(?:(?P<days>[\d.]+)D)?"
    r"(?:T(?:(?P<hours>[\d.]+)H)?(?:(?P<minutes>[\d.]+)M)?(?:(?P<seconds>[\d.]+)S)?)?$"
)
_TEMPLATE_RE = re.compile(r"\$(\$|\w+)(%0\d+[du])?\$")
_SEGMENT_CAP = 200_000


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


def _local(tag: object) -> str:
    """네임스페이스를 제거한 태그 이름."""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _children(element, name: str) -> list:
    """네임스페이스와 무관하게 직계 자식을 이름으로 찾는다."""
    return [c for c in element if _local(c.tag) == name]


def _descendants(element, name: str) -> list:
    return [c for c in element.iter() if _local(c.tag) == name]


def _first(element, name: str):
    found = _children(element, name)
    return found[0] if found else None


def _resolve_base(element, parent_base: str) -> str:
    """해당 레벨의 BaseURL 을 부모 base 에 이어붙인다."""
    base_url_el = _first(element, "BaseURL")
    if base_url_el is None or not (base_url_el.text or "").strip():
        return parent_base
    return urljoin(parent_base, base_url_el.text.strip())


def _fill_template(
    template: str,
    *,
    rep_id: str,
    bandwidth: int | None,
    number: int | None = None,
    time: int | None = None,
) -> str:
    """SegmentTemplate 의 치환 변수를 실제 값으로 바꾼다."""
    values: dict[str, object] = {
        "RepresentationID": rep_id,
        "Bandwidth": bandwidth if bandwidth is not None else 0,
        "Number": number,
        "Time": time,
    }

    def _replace(match: re.Match[str]) -> str:
        name, fmt = match.group(1), match.group(2)
        if name == "$":
            return "$"
        if name not in values or values[name] is None:
            raise ManifestError(f"SegmentTemplate 의 {name} 변수를 채울 수 없습니다.")
        value = values[name]
        if fmt:
            return ("%" + fmt[1:]) % value
        return str(value)

    return _TEMPLATE_RE.sub(_replace, template)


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


def _timeline_entries(template_el) -> list[tuple[int, int]] | None:
    """SegmentTimeline 을 (시작시각, 지속시간) 목록으로 펼친다."""
    timeline = _first(template_el, "SegmentTimeline")
    if timeline is None:
        return None

    entries: list[tuple[int, int]] = []
    current = 0
    for s in _children(timeline, "S"):
        raw_t = s.get("t")
        if raw_t is not None:
            current = int(raw_t)
        duration = int(s.get("d", "0"))
        repeat = int(s.get("r", "0"))
        if duration <= 0:
            raise ManifestError("SegmentTimeline 의 S 지속시간이 유효하지 않습니다.")
        for _ in range(repeat + 1):
            entries.append((current, duration))
            current += duration
            if len(entries) > _SEGMENT_CAP:
                raise ManifestError("세그먼트 수가 처리 한도를 넘었습니다.")
    if not entries:
        raise ManifestError("SegmentTimeline 에 S 항목이 없습니다.")
    return entries


def _build_segments(
    template_el,
    base: str,
    rep_id: str,
    bandwidth: int | None,
    total_duration: float | None,
) -> tuple[Segment, ...]:
    """SegmentTemplate 으로부터 초기화 세그먼트와 미디어 세그먼트를 만든다."""
    media_tpl = template_el.get("media")
    if not media_tpl:
        raise ManifestError("SegmentTemplate 에 media 속성이 없습니다.")

    timescale = float(template_el.get("timescale", "1"))
    if timescale <= 0:
        raise ManifestError("SegmentTemplate 의 timescale 이 유효하지 않습니다.")

    segments: list[Segment] = []
    index = 0

    init_tpl = template_el.get("initialization")
    if init_tpl:
        init_url = _fill_template(init_tpl, rep_id=rep_id, bandwidth=bandwidth)
        segments.append(
            Segment(
                index=index,
                url=urljoin(base, init_url),
                duration=0.0,
                is_init=True,
            )
        )
        index += 1

    start_number = int(template_el.get("startNumber", "1"))
    timeline = _timeline_entries(template_el)

    if timeline is not None:
        for offset, (start_time, ticks) in enumerate(timeline):
            url = _fill_template(
                media_tpl,
                rep_id=rep_id,
                bandwidth=bandwidth,
                number=start_number + offset,
                time=start_time,
            )
            segments.append(
                Segment(index=index, url=urljoin(base, url), duration=ticks / timescale)
            )
            index += 1
        return tuple(segments)

    raw_duration = template_el.get("duration")
    if not raw_duration:
        raise ManifestError(
            "SegmentTemplate 에 duration 도 SegmentTimeline 도 없습니다.",
            hint="지원하지 않는 DASH 구성입니다.",
        )
    seg_seconds = float(raw_duration) / timescale
    if seg_seconds <= 0:
        raise ManifestError("SegmentTemplate 의 duration 이 유효하지 않습니다.")
    if total_duration is None:
        raise ManifestError(
            "전체 재생 시간을 알 수 없어 세그먼트 개수를 계산할 수 없습니다.",
            hint="라이브 스트림이거나 mediaPresentationDuration 이 없는 MPD 입니다.",
        )

    count = math.ceil(total_duration / seg_seconds)
    if count > _SEGMENT_CAP:
        raise ManifestError("세그먼트 수가 처리 한도를 넘었습니다.")

    for offset in range(count):
        url = _fill_template(
            media_tpl,
            rep_id=rep_id,
            bandwidth=bandwidth,
            number=start_number + offset,
            time=int(offset * float(raw_duration)),
        )
        segments.append(
            Segment(index=index, url=urljoin(base, url), duration=seg_seconds)
        )
        index += 1

    return tuple(segments)


def _classify(rep, adaptation) -> tuple[bool, bool]:
    """(is_video, is_audio) 판정."""
    mime = (rep.get("mimeType") or adaptation.get("mimeType") or "").lower()
    content_type = (adaptation.get("contentType") or "").lower()

    is_audio = mime.startswith("audio") or content_type == "audio"
    is_video = mime.startswith("video") or content_type == "video"
    if not is_audio and not is_video:
        # mimeType 이 없으면 해상도 유무로 판단한다
        is_video = rep.get("height") is not None
        is_audio = not is_video
    return is_video, is_audio


def parse_mpd(content: str, base_url: str) -> DashParseResult:
    """MPD 문서에서 비디오/오디오 스트림 목록을 뽑는다."""
    try:
        root = etree.fromstring(content.encode("utf-8"))
    except etree.XMLSyntaxError as exc:
        raise ManifestError("MPD 를 XML 로 해석할 수 없습니다.", hint=str(exc)) from exc

    if _local(root.tag) != "MPD":
        raise ManifestError(f"최상위 요소가 MPD 가 아닙니다: {_local(root.tag)}")

    _assert_no_drm(root)

    is_live = (root.get("type") or "static").lower() == "dynamic"
    duration = parse_iso8601_duration(root.get("mediaPresentationDuration"))
    mpd_base = _resolve_base(root, base_url)

    video: list[DashStream] = []
    audio: list[DashStream] = []

    for period in _children(root, "Period"):
        period_base = _resolve_base(period, mpd_base)

        for adaptation in _children(period, "AdaptationSet"):
            set_base = _resolve_base(adaptation, period_base)
            language = adaptation.get("lang")
            set_template = _first(adaptation, "SegmentTemplate")

            for rep in _children(adaptation, "Representation"):
                rep_base = _resolve_base(rep, set_base)
                template = _first(rep, "SegmentTemplate") or set_template
                if template is None:
                    continue

                rep_id = rep.get("id") or ""
                raw_bandwidth = rep.get("bandwidth")
                bandwidth = int(raw_bandwidth) if raw_bandwidth else None
                is_video, is_audio = _classify(rep, adaptation)

                segments = _build_segments(
                    template, rep_base, rep_id, bandwidth, duration
                )
                first_url = segments[0].url if segments else rep_base

                if is_audio:
                    audio.append(
                        DashStream(
                            representation_id=rep_id,
                            segments=segments,
                            audio=AudioTrack(
                                url=first_url,
                                group_id=adaptation.get("id"),
                                language=language,
                                name=language,
                                is_default=True,
                            ),
                        )
                    )
                    continue

                width = rep.get("width") or adaptation.get("width")
                height = rep.get("height") or adaptation.get("height")
                video.append(
                    DashStream(
                        representation_id=rep_id,
                        segments=segments,
                        variant=Variant(
                            url=first_url,
                            bandwidth=bandwidth,
                            width=int(width) if width else None,
                            height=int(height) if height else None,
                            codecs=rep.get("codecs") or adaptation.get("codecs"),
                            frame_rate=_parse_frame_rate(
                                rep.get("frameRate") or adaptation.get("frameRate")
                            ),
                            mime_type=(
                                rep.get("mimeType") or adaptation.get("mimeType")
                            ),
                        ),
                    )
                )

    if not video and not audio:
        raise ManifestError(
            "MPD 에서 재생 가능한 스트림을 찾지 못했습니다.",
            hint="Period/AdaptationSet/Representation 구성을 확인하세요.",
        )

    return DashParseResult(
        video=tuple(video),
        audio=tuple(audio),
        duration=duration,
        is_live=is_live,
    )
