"""HLS(m3u8) 매니페스트 파싱.

I/O 없는 순수 함수만 둔다. 네트워크 접근은 loader.py 가 담당한다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin

import m3u8

from ..errors import DrmProtectedError, ManifestError
from ..models import AudioTrack, EncryptionKey, Segment, SubtitleTrack, Variant

_BYTERANGE_RE = re.compile(r"^\s*(\d+)(?:@(\d+))?\s*$")


@dataclass(frozen=True, slots=True)
class MediaPlaylistResult:
    """미디어 플레이리스트 파싱 결과."""

    segments: tuple[Segment, ...]
    duration: float
    is_live: bool
    target_duration: float = 0.0
    from_start: bool = True  # 방송 시작부터 전부 담고 있는가


def _require_m3u8(content: str) -> str:
    """m3u8 본문인지 확인하고 BOM/공백을 정리해 반환한다."""
    text = content.lstrip("\ufeff").strip()
    if not text.startswith("#EXTM3U"):
        preview = text[:60].replace("\n", " ")
        raise ManifestError(
            "m3u8 형식이 아닙니다 (#EXTM3U 로 시작하지 않음).",
            hint=f"받은 내용 앞부분: {preview!r}",
        )
    return text


def is_master_playlist(content: str) -> bool:
    """마스터(화질 목록) 플레이리스트면 True, 미디어(세그먼트 목록)면 False."""
    text = _require_m3u8(content)
    return "#EXT-X-STREAM-INF" in text


def _parse_iv(raw: str | None) -> bytes | None:
    """'0x...' 형태의 IV 를 16바이트로 변환한다. 없으면 None."""
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.lower().startswith("0x"):
        cleaned = cleaned[2:]
    try:
        value = bytes.fromhex(cleaned)
    except ValueError as exc:
        raise ManifestError(f"EXT-X-KEY 의 IV 값을 해석할 수 없습니다: {raw!r}") from exc
    if len(value) != 16:
        raise ManifestError(f"IV 길이가 16바이트가 아닙니다 ({len(value)}바이트).")
    return value


def _build_key(raw_key: object, base_url: str) -> EncryptionKey | None:
    """m3u8 Key 객체를 EncryptionKey 로 변환한다. DRM 이면 거부."""
    if raw_key is None:
        return None

    method = (getattr(raw_key, "method", "") or "").strip()
    if not method or method.upper() == "NONE":
        return None

    uri = getattr(raw_key, "uri", None)
    key = EncryptionKey(
        method=method.upper(),
        uri=urljoin(base_url, uri) if uri else None,
        iv=_parse_iv(getattr(raw_key, "iv", None)),
        key_format=getattr(raw_key, "keyformat", None),
    )

    if key.is_drm:
        raise DrmProtectedError(
            f"DRM 으로 보호된 스트림입니다 (METHOD={key.method}, "
            f"KEYFORMAT={key.key_format}).",
            hint="vdl 은 DRM 우회를 수행하지 않습니다.",
        )
    if not key.is_plain_aes128:
        raise ManifestError(f"지원하지 않는 암호화 방식입니다: {key.method}")
    return key


def _parse_byterange(raw: str | None, previous_end: int) -> tuple[int, int] | None:
    """'length@offset' 을 (start, length) 로 변환한다.

    offset 이 없으면 직전 세그먼트가 끝난 지점부터 이어진다 (RFC 8216).
    """
    if not raw:
        return None
    match = _BYTERANGE_RE.match(raw)
    if not match:
        raise ManifestError(f"EXT-X-BYTERANGE 값을 해석할 수 없습니다: {raw!r}")
    length = int(match.group(1))
    start = int(match.group(2)) if match.group(2) is not None else previous_end
    return (start, length)


def parse_master(
    content: str, base_url: str
) -> tuple[tuple[Variant, ...], tuple[AudioTrack, ...]]:
    """마스터 플레이리스트에서 화질 목록과 오디오 트랙 목록을 뽑는다."""
    text = _require_m3u8(content)
    parsed = m3u8.loads(text)

    variants: list[Variant] = []
    for playlist in parsed.playlists:
        info = playlist.stream_info
        resolution = getattr(info, "resolution", None) or (None, None)
        variants.append(
            Variant(
                url=urljoin(base_url, playlist.uri),
                bandwidth=getattr(info, "bandwidth", None),
                width=resolution[0],
                height=resolution[1],
                codecs=getattr(info, "codecs", None),
                frame_rate=getattr(info, "frame_rate", None),
                audio_group=getattr(info, "audio", None),
            )
        )

    if not variants:
        raise ManifestError(
            "마스터 플레이리스트에 재생 가능한 화질이 없습니다.",
            hint="EXT-X-STREAM-INF 항목이 비어 있습니다.",
        )

    audio_tracks: list[AudioTrack] = []
    for media in parsed.media:
        if (media.type or "").upper() != "AUDIO" or not media.uri:
            continue
        raw_channels = getattr(media, "channels", None)
        audio_tracks.append(
            AudioTrack(
                url=urljoin(base_url, media.uri),
                group_id=media.group_id,
                language=media.language,
                name=media.name,
                is_default=(media.default or "").upper() == "YES",
                channels=int(raw_channels) if raw_channels else None,
            )
        )

    return tuple(variants), tuple(audio_tracks)


def parse_subtitles(content: str, base_url: str) -> tuple[SubtitleTrack, ...]:
    """마스터 플레이리스트에서 자막 트랙을 뽑는다."""
    found: dict[str, SubtitleTrack] = {}
    for media in m3u8.loads(_require_m3u8(content)).media:
        if (media.type or "").upper() != "SUBTITLES" or not media.uri:
            continue
        url = urljoin(base_url, media.uri)
        found.setdefault(
            url,
            SubtitleTrack(
                url=url,
                language=media.language,
                name=media.name,
                group_id=media.group_id,
                is_default=(media.default or "").upper() == "YES",
                is_playlist=True,
            ),
        )
    return tuple(found.values())


def _collect_segments(parsed: m3u8.M3U8, base_url: str) -> tuple[Segment, ...]:
    """초기화 조각을 필요한 자리에 끼워 넣으며 받을 순서대로 늘어놓는다."""
    segments: list[Segment] = []
    index = 0
    previous_end = 0
    current_init: tuple[str, str | None] | None = None
    # IV 가 생략된 AES-128 은 이 일련번호가 곧 IV 가 된다 (RFC 8216)
    sequence = int(parsed.media_sequence or 0)

    for raw_segment in parsed.segments:
        init = getattr(raw_segment, "init_section", None)
        if init is not None and init.uri:
            init_url = urljoin(base_url, init.uri)
            init_range = getattr(init, "byterange", None)
            # 광고가 끝나고 본편으로 돌아오면 같은 초기화 조각도 다시 필요하다
            if (init_url, init_range) != current_init:
                current_init = (init_url, init_range)
                segments.append(
                    Segment(
                        index=index,
                        url=init_url,
                        duration=0.0,
                        key=None,
                        byte_range=_parse_byterange(init_range, 0),
                        is_init=True,
                    )
                )
                index += 1

        byte_range = _parse_byterange(
            getattr(raw_segment, "byterange", None), previous_end
        )
        if byte_range:
            previous_end = byte_range[0] + byte_range[1]

        segments.append(
            Segment(
                index=index,
                url=urljoin(base_url, raw_segment.uri),
                duration=float(raw_segment.duration or 0.0),
                key=_build_key(raw_segment.key, base_url),
                byte_range=byte_range,
                is_init=False,
                media_sequence=sequence,
            )
        )
        index += 1
        sequence += 1
    return tuple(segments)


def parse_media_playlist(content: str, base_url: str) -> MediaPlaylistResult:
    """미디어 플레이리스트에서 세그먼트 목록을 뽑는다.

    EXT-X-MAP(초기화 세그먼트)이 있으면 index 0 으로 맨 앞에 넣는다.
    """
    text = _require_m3u8(content)
    parsed = m3u8.loads(text)

    if not parsed.segments:
        raise ManifestError(
            "플레이리스트에 세그먼트가 하나도 없습니다.",
            hint="빈 플레이리스트이거나 아직 준비되지 않은 스트림일 수 있습니다.",
        )

    segments = _collect_segments(parsed, base_url)
    duration = sum(s.duration for s in segments)
    playlist_type = (parsed.playlist_type or "").lower()
    return MediaPlaylistResult(
        segments=segments,
        duration=duration,
        is_live=not parsed.is_endlist and playlist_type != "vod",
        target_duration=float(parsed.target_duration or 0.0),
        # 번호가 0/1 이면 앞쪽 조각이 아직 하나도 밀려나지 않은 것이다
        from_start=playlist_type == "event" or int(parsed.media_sequence or 0) <= 1,
    )
