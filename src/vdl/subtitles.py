"""자막 변환. WebVTT / TTML / SRT 를 읽어 SRT 로 통일한다.

I/O 없는 순수 함수만 둔다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Iterable, Sequence

from lxml import etree

from .errors import ManifestError

_TIME = r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})"
_CUE_RE = re.compile(rf"^\s*{_TIME}\s*-->\s*{_TIME}")
_MAP_RE = re.compile(r"^X-TIMESTAMP-MAP=(.+)$", re.MULTILINE)
_LOCAL_RE = re.compile(rf"LOCAL:{_TIME}")
_MPEGTS_RE = re.compile(r"MPEGTS:(\d+)")
_DROP_TAG_RE = re.compile(r"</?(?!/?[biu]>)[^<>]*>")
_ENTITIES = (
    ("&nbsp;", " "), ("&lrm;", ""), ("&rlm;", ""),
    ("&lt;", "<"), ("&gt;", ">"), ("&amp;", "&"),
)
_MPEGTS_CLOCK = 90_000
_JOIN_GAP = 0.05


@dataclass(frozen=True, slots=True)
class Cue:
    """자막 한 줄. 시각은 초 단위."""

    start: float
    end: float
    text: str


def _seconds(parts: Sequence[str | None]) -> float:
    hours, minutes, seconds, millis = parts
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(millis) / 1000


def _clean(text: str) -> str:
    text = _DROP_TAG_RE.sub("", text)
    for entity, plain in _ENTITIES:
        text = text.replace(entity, plain)
    return text.strip()


def parse_cues(text: str) -> tuple[Cue, ...]:
    """WebVTT 또는 SRT 본문에서 자막을 읽는다."""
    cues: list[Cue] = []
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    for block in re.split(r"\n[ \t]*\n", normalized):
        lines = block.strip("\n").split("\n")
        for position, line in enumerate(lines):
            match = _CUE_RE.match(line)
            if not match:
                continue
            body = _clean("\n".join(lines[position + 1 :]))
            start, end = _seconds(match.groups()[:4]), _seconds(match.groups()[4:])
            if body and end > start:
                cues.append(Cue(start, end, body))
            break
    return tuple(cues)


def _stream_offset(text: str) -> float | None:
    """HLS 조각의 X-TIMESTAMP-MAP 이 뜻하는 시각 차이."""
    header = _MAP_RE.search(text[:2000].replace("\r", "\n"))
    if not header:
        return None
    mpegts, local = _MPEGTS_RE.search(header[1]), _LOCAL_RE.search(header[1])
    if not mpegts:
        return None
    base = _seconds(local.groups()) if local else 0.0
    return int(mpegts[1]) / _MPEGTS_CLOCK - base


def merge_vtt(texts: Iterable[str]) -> tuple[Cue, ...]:
    """나뉜 WebVTT 조각들을 하나로 잇는다.

    첫 조각의 기준 시각을 0 으로 보고 나머지를 맞춘다. 조각 경계에 걸쳐
    반복된 자막은 하나로 합친다.
    """
    first: float | None = None
    merged: list[Cue] = []
    for text in texts:
        offset = _stream_offset(text)
        if first is None:
            first = offset
        shift = offset - first if offset is not None and first is not None else 0.0
        for cue in parse_cues(text):
            merged.append(Cue(max(0.0, cue.start + shift), cue.end + shift, cue.text))
    return _collapse(merged)


def _collapse(cues: Iterable[Cue]) -> tuple[Cue, ...]:
    out: list[Cue] = []
    for cue in sorted(cues, key=lambda c: (c.start, c.end)):
        last = out[-1] if out else None
        if last and last.text == cue.text and cue.start <= last.end + _JOIN_GAP:
            out[-1] = replace(last, end=max(last.end, cue.end))
        else:
            out.append(cue)
    return tuple(out)


# ----------------------------------------------------------------------
# TTML
# ----------------------------------------------------------------------

_CLOCK_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})(?:\.(\d+)|:(\d+))?$")
_OFFSET_RE = re.compile(r"^(\d+(?:\.\d+)?)(h|ms|m|s|f|t)$")
_UNITS = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}


def _ttml_time(raw: str, frame_rate: float, tick_rate: float) -> float:
    clock = _CLOCK_RE.match(raw)
    if clock:
        whole = int(clock[1]) * 3600 + int(clock[2]) * 60 + int(clock[3])
        fraction = float(f"0.{clock[4]}") if clock[4] else 0.0
        return whole + fraction + int(clock[5] or 0) / frame_rate
    offset = _OFFSET_RE.match(raw)
    if not offset:
        raise ManifestError(f"자막 시각을 해석할 수 없습니다: {raw!r}")
    value, unit = float(offset[1]), offset[2]
    if unit == "f":
        return value / frame_rate
    if unit == "t":
        return value / tick_rate
    return value * _UNITS[unit]


def _local(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _ttml_text(node) -> str:
    pieces = [node.text or ""]
    for child in node:
        pieces.append("\n" if _local(child.tag) == "br" else _ttml_text(child))
        pieces.append(child.tail or "")
    return "".join(pieces)


def parse_ttml(body: bytes) -> tuple[Cue, ...]:
    """TTML(DFXP) 자막을 읽는다."""
    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        root = etree.fromstring(body, parser)
    except etree.XMLSyntaxError as exc:
        raise ManifestError("TTML 자막을 해석할 수 없습니다.", hint=str(exc)) from exc

    rates = {_local(k): v for k, v in root.attrib.items()}
    frame_rate = float(rates.get("frameRate", 30))
    tick_rate = float(rates.get("tickRate", 1))
    cues: list[Cue] = []
    for node in root.iter():
        begin = node.get("begin")
        if _local(node.tag) != "p" or not begin:
            continue
        start = _ttml_time(begin, frame_rate, tick_rate)
        if node.get("end"):
            end = _ttml_time(node.get("end"), frame_rate, tick_rate)
        elif node.get("dur"):
            end = start + _ttml_time(node.get("dur"), frame_rate, tick_rate)
        else:
            continue
        lines = (" ".join(x.split()) for x in _ttml_text(node).split("\n"))
        text = "\n".join(x for x in lines if x)
        if text and end > start:
            cues.append(Cue(start, end, text))
    return _collapse(cues)


# ----------------------------------------------------------------------
# SRT
# ----------------------------------------------------------------------


def _stamp(seconds: float) -> str:
    total = round(seconds * 1000)
    hours, rest = divmod(total, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def to_srt(cues: Sequence[Cue]) -> str:
    """SRT 본문을 만든다. 본문 속 빈 줄은 자막을 끊어버리므로 없앤다."""
    blocks = []
    for number, cue in enumerate(cues, start=1):
        text = "\n".join(line for line in cue.text.split("\n") if line.strip())
        blocks.append(f"{number}\n{_stamp(cue.start)} --> {_stamp(cue.end)}\n{text}\n")
    return "\n".join(blocks)


def decode_document(bodies: Sequence[bytes]) -> tuple[Cue, ...]:
    """받아온 자막 조각들의 형식을 알아내 읽는다."""
    head = bodies[0][:512].lstrip(b"\xef\xbb\xbf \r\n\t") if bodies else b""
    if head[4:8] in {b"ftyp", b"styp", b"moof", b"sidx"}:
        raise ManifestError("mp4 안에 든 자막(stpp/wvtt)은 지원하지 않습니다.")
    if head.startswith(b"<"):
        return _collapse(cue for body in bodies for cue in parse_ttml(body))
    return merge_vtt(body.decode("utf-8", errors="replace") for body in bodies)
