"""vdl 전역 도메인 모델.

모든 모델은 frozen dataclass 다. 상태를 바꿔야 할 때는
dataclasses.replace() 로 새 객체를 만든다 (불변성 원칙).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping
from urllib.parse import urlsplit

from .cookies import Cookie, cookie_header

# 요청 헤더 중 그대로 재사용하면 안 되는 것들
_VOLATILE_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "connection",
        "sec-fetch-dest",
        "sec-fetch-mode",
        "sec-fetch-site",
        ":authority",
        ":method",
        ":path",
        ":scheme",
        # 브라우저는 br/zstd 를 받지만 httpx 는 풀지 못한다
        "accept-encoding",
        # 특정 요청 한 번에만 의미가 있는 조건들
        "range",
        "if-range",
        "if-none-match",
        "if-modified-since",
    }
)

# 받은 호스트를 벗어나면 안 되는 인증 정보
_CREDENTIAL_HEADERS = ("cookie", "authorization")


def _may_share_credentials(origin: str | None, target: str) -> bool:
    """origin 에 보냈던 인증 정보를 target 에도 보내도 되는지."""
    if not origin:
        return False
    source, dest = urlsplit(origin), urlsplit(target)
    if (source.hostname or "").lower() != (dest.hostname or "").lower():
        return False
    return not (source.scheme == "https" and dest.scheme != "https")


class MediaKind(str, Enum):
    """탐지된 미디어 소스의 컨테이너 종류."""

    HLS = "hls"
    DASH = "dash"
    DIRECT = "direct"

    @property
    def label(self) -> str:
        return {
            MediaKind.HLS: "HLS (m3u8)",
            MediaKind.DASH: "DASH (mpd)",
            MediaKind.DIRECT: "직접 파일",
        }[self]


class DiscoveryMethod(str, Enum):
    """소스를 어떤 경로로 찾았는지."""

    STATIC = "static"
    BROWSER = "browser"


@dataclass(frozen=True, slots=True)
class RequestContext:
    """스트림 요청에 재사용할 HTTP 컨텍스트.

    403 의 대부분은 Referer/Cookie 누락이 원인이다. 소스를 발견한
    바로 그 요청의 헤더를 보관했다가 이후 모든 요청에 재사용한다.
    """

    headers: Mapping[str, str] = field(default_factory=dict)
    page_url: str | None = None
    # 위 헤더가 실제로 전송됐던 주소. 인증 정보를 어디까지 보낼지 판단한다.
    origin_url: str | None = None
    cookies: tuple[Cookie, ...] = ()

    def headers_for(self, url: str) -> dict[str, str]:
        """url 에 보낼 헤더. 인증 정보는 허용된 곳에만 붙인다."""
        out = self.merged()
        if not _may_share_credentials(self.origin_url or self.page_url, url):
            for name in _CREDENTIAL_HEADERS:
                out.pop(name, None)
        if "cookie" not in out:
            stored = cookie_header(self.cookies, url)
            if stored:
                out["cookie"] = stored
        return out

    def merged(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        """재사용 가능한 헤더만 골라 소문자 키로 정규화해 반환한다."""
        out = {
            k.lower(): v
            for k, v in self.headers.items()
            if k.lower() not in _VOLATILE_HEADERS
        }
        if self.page_url and "referer" not in out:
            out["referer"] = self.page_url
        if extra:
            out.update({k.lower(): v for k, v in extra.items()})
        return out


@dataclass(frozen=True, slots=True)
class MediaSource:
    """페이지에서 발견한 재생 가능한 스트림 후보 하나."""

    url: str
    kind: MediaKind
    context: RequestContext
    found_by: DiscoveryMethod
    content_type: str | None = None
    content_length: int | None = None
    title_hint: str | None = None

    @property
    def score(self) -> int:
        """후보 정렬용 우선순위. 높을수록 진짜 본편일 가능성이 크다."""
        base = {MediaKind.HLS: 30, MediaKind.DASH: 25, MediaKind.DIRECT: 10}[self.kind]
        # 브라우저가 실제로 요청한 URL 은 정적 추측보다 신뢰도가 높다
        if self.found_by is DiscoveryMethod.BROWSER:
            base += 5
        # 광고/미리보기로 흔히 쓰이는 경로는 감점
        lowered = self.url.lower()
        if any(bad in lowered for bad in ("/ads/", "advert", "preview", "trailer")):
            base -= 20
        # 큰 직접 파일은 진짜 본편일 확률이 높다
        if self.content_length and self.content_length > 5_000_000:
            base += 5
        return base


@dataclass(frozen=True, slots=True)
class EncryptionKey:
    """HLS EXT-X-KEY 정보.

    method 가 AES-128 이고 uri 가 평문으로 접근 가능하면 표준 HLS 이므로
    복호화한다. SAMPLE-AES / DRM 계열은 DrmProtectedError 로 거부한다.
    """

    method: str
    uri: str | None = None
    iv: bytes | None = None
    key_format: str | None = None

    @property
    def is_plain_aes128(self) -> bool:
        if self.method.upper() != "AES-128":
            return False
        fmt = (self.key_format or "identity").lower()
        return fmt == "identity"

    @property
    def is_drm(self) -> bool:
        method = self.method.upper()
        if method in {"SAMPLE-AES", "SAMPLE-AES-CTR", "SAMPLE-AES-CENC"}:
            return True
        fmt = (self.key_format or "identity").lower()
        return fmt != "identity"


@dataclass(frozen=True, slots=True)
class Segment:
    """다운로드 단위 하나."""

    index: int
    url: str
    duration: float = 0.0
    key: EncryptionKey | None = None
    byte_range: tuple[int, int] | None = None  # (start, length)
    is_init: bool = False
    # EXT-X-MEDIA-SEQUENCE 기준 일련번호. IV 가 명시되지 않은 AES-128 에서
    # 이 값이 곧 IV 가 되므로 index 와 별도로 보관한다.
    media_sequence: int | None = None


@dataclass(frozen=True, slots=True)
class Variant:
    """하나의 화질 선택지 (HLS variant / DASH representation)."""

    url: str
    bandwidth: int | None = None
    width: int | None = None
    height: int | None = None
    codecs: str | None = None
    frame_rate: float | None = None
    audio_group: str | None = None  # HLS: 별도 오디오 그룹 ID
    mime_type: str | None = None

    @property
    def resolution_label(self) -> str:
        if self.height:
            return f"{self.height}p"
        if self.bandwidth:
            return f"{self.bandwidth // 1000}kbps"
        return "unknown"

    @property
    def sort_key(self) -> tuple[int, int, int]:
        """화질 비교 기준. 높을수록 고화질."""
        return (self.height or 0, self.width or 0, self.bandwidth or 0)


@dataclass(frozen=True, slots=True)
class AudioTrack:
    """HLS/DASH 의 분리된 오디오 트랙."""

    url: str
    group_id: str | None = None
    language: str | None = None
    name: str | None = None
    is_default: bool = False
    channels: int | None = None


@dataclass(frozen=True, slots=True)
class SubtitleTrack:
    """자막 트랙 하나. segments 가 비어 있으면 url 을 읽어야 한다."""

    url: str
    language: str | None = None
    name: str | None = None
    group_id: str | None = None
    is_default: bool = False
    is_playlist: bool = False
    segments: tuple[Segment, ...] = ()

    @property
    def label(self) -> str:
        return self.language or self.name or "und"


@dataclass(frozen=True, slots=True)
class StreamManifest:
    """매니페스트 파싱 결과."""

    source: MediaSource
    variants: tuple[Variant, ...] = ()
    audio_tracks: tuple[AudioTrack, ...] = ()
    is_live: bool = False
    duration: float | None = None

    @property
    def has_separate_audio(self) -> bool:
        return bool(self.audio_tracks)


@dataclass(frozen=True, slots=True)
class DownloadPlan:
    """실제 다운로드에 필요한 모든 정보의 최종 스냅샷."""

    video_segments: tuple[Segment, ...]
    audio_segments: tuple[Segment, ...]
    context: RequestContext
    output_path: str
    variant: Variant | None = None
    audio_track: AudioTrack | None = None
    total_duration: float | None = None

    @property
    def needs_mux(self) -> bool:
        return bool(self.audio_segments)
