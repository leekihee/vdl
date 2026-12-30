"""vdl 예외 계층.

모든 예외는 VdlError 를 상속한다. CLI 는 VdlError 만 잡아서
사용자에게 읽을 수 있는 메시지를 보여주고, 그 밖의 예외는
버그로 간주해 스택트레이스를 그대로 노출한다.
"""

from __future__ import annotations


class VdlError(Exception):
    """vdl 이 의도적으로 발생시키는 모든 오류의 기반 클래스."""

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint

    def __str__(self) -> str:
        if self.hint:
            return f"{self.message}\n  힌트: {self.hint}"
        return self.message


class ConfigError(VdlError):
    """설정값이 유효하지 않을 때."""


class DetectionError(VdlError):
    """페이지에서 재생 가능한 스트리밍 소스를 찾지 못했을 때."""


class BrowserUnavailableError(DetectionError):
    """Playwright 또는 Chromium 이 설치되지 않았을 때."""


class ManifestError(VdlError):
    """매니페스트(m3u8/mpd)를 가져오거나 해석하지 못했을 때."""


class DrmProtectedError(ManifestError):
    """Widevine/PlayReady/FairPlay 등 DRM 이 적용된 스트림일 때.

    vdl 은 DRM 우회를 수행하지 않는다.
    """


class VariantSelectionError(VdlError):
    """요청한 화질을 찾을 수 없을 때."""


class DownloadError(VdlError):
    """세그먼트 또는 파일 다운로드가 최종 실패했을 때."""


class DecryptionError(DownloadError):
    """AES-128 복호화에 실패했을 때."""


class FFmpegError(VdlError):
    """ffmpeg 이 없거나 실행에 실패했을 때."""
