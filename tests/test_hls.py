"""HLS 매니페스트 파서 테스트."""

from __future__ import annotations

import pytest

from vdl.errors import DrmProtectedError, ManifestError
from vdl.manifest.hls import is_master_playlist, parse_master, parse_media_playlist

from .fixtures import (
    MASTER_NO_AUDIO_GROUP,
    MASTER_PLAYLIST,
    MEDIA_PLAYLIST_AES128,
    MEDIA_PLAYLIST_BYTERANGE,
    MEDIA_PLAYLIST_DRM,
    MEDIA_PLAYLIST_FMP4,
    MEDIA_PLAYLIST_LIVE,
    MEDIA_PLAYLIST_VOD,
)

BASE = "https://cdn.example.com/video/master.m3u8"


class TestIsMasterPlaylist:
    def test_master_is_detected(self):
        assert is_master_playlist(MASTER_PLAYLIST) is True

    def test_media_is_not_master(self):
        assert is_master_playlist(MEDIA_PLAYLIST_VOD) is False

    def test_garbage_raises(self):
        with pytest.raises(ManifestError):
            is_master_playlist("이건 m3u8 이 아닙니다")


class TestParseMaster:
    def test_all_variants_parsed(self):
        variants, _ = parse_master(MASTER_PLAYLIST, BASE)
        assert len(variants) == 3

    def test_variant_attributes(self):
        variants, _ = parse_master(MASTER_PLAYLIST, BASE)
        top = max(variants, key=lambda v: v.sort_key)
        assert top.height == 1080
        assert top.width == 1920
        assert top.bandwidth == 5800000
        assert top.frame_rate == pytest.approx(59.94)
        assert top.audio_group == "aud1"

    def test_relative_urls_resolved_against_base(self):
        variants, _ = parse_master(MASTER_PLAYLIST, BASE)
        urls = {v.url for v in variants}
        assert "https://cdn.example.com/video/v0/index.m3u8" in urls
        assert "https://cdn.example.com/video/v2/index.m3u8" in urls

    def test_audio_tracks_parsed(self):
        _, audio = parse_master(MASTER_PLAYLIST, BASE)
        assert len(audio) == 2
        korean = next(a for a in audio if a.language == "ko")
        assert korean.is_default is True
        assert korean.name == "Korean"
        assert korean.channels == 2
        assert korean.url == "https://cdn.example.com/video/audio/ko/index.m3u8"

    def test_master_without_audio_group(self):
        variants, audio = parse_master(MASTER_NO_AUDIO_GROUP, BASE)
        assert len(variants) == 2
        assert audio == ()
        assert all(v.audio_group is None for v in variants)

    def test_resolution_label(self):
        variants, _ = parse_master(MASTER_PLAYLIST, BASE)
        labels = sorted(v.resolution_label for v in variants)
        assert labels == ["1080p", "360p", "720p"]


class TestParseMediaPlaylist:
    def test_vod_segments(self):
        result = parse_media_playlist(MEDIA_PLAYLIST_VOD, BASE)
        assert len(result.segments) == 3
        assert result.is_live is False

    def test_segment_urls_and_indices(self):
        result = parse_media_playlist(MEDIA_PLAYLIST_VOD, BASE)
        assert result.segments[0].url == "https://cdn.example.com/video/seg0.ts"
        assert result.segments[2].url == "https://cdn.example.com/video/sub/seg2.ts"
        assert [s.index for s in result.segments] == [0, 1, 2]

    def test_total_duration(self):
        result = parse_media_playlist(MEDIA_PLAYLIST_VOD, BASE)
        assert result.duration == pytest.approx(15.015)

    def test_live_playlist_flagged(self):
        result = parse_media_playlist(MEDIA_PLAYLIST_LIVE, BASE)
        assert result.is_live is True

    def test_aes128_key_attached_to_segments(self):
        result = parse_media_playlist(MEDIA_PLAYLIST_AES128, BASE)
        assert all(s.key is not None for s in result.segments)
        key = result.segments[0].key
        assert key.method == "AES-128"
        assert key.uri == "https://cdn.example.com/key.bin"
        assert key.is_plain_aes128 is True
        assert key.is_drm is False

    def test_aes128_iv_parsed_as_16_bytes(self):
        result = parse_media_playlist(MEDIA_PLAYLIST_AES128, BASE)
        iv = result.segments[0].key.iv
        assert isinstance(iv, bytes)
        assert len(iv) == 16
        assert iv.hex().upper() == "0123456789ABCDEF0123456789ABCDEF"

    def test_drm_playlist_rejected(self):
        with pytest.raises(DrmProtectedError):
            parse_media_playlist(MEDIA_PLAYLIST_DRM, BASE)

    def test_fmp4_init_segment_is_first(self):
        result = parse_media_playlist(MEDIA_PLAYLIST_FMP4, BASE)
        assert result.segments[0].is_init is True
        assert result.segments[0].url == "https://cdn.example.com/video/init.mp4"
        assert len(result.segments) == 3
        assert [s.index for s in result.segments] == [0, 1, 2]

    def test_byterange_parsed(self):
        result = parse_media_playlist(MEDIA_PLAYLIST_BYTERANGE, BASE)
        assert result.segments[0].byte_range == (0, 75232)
        assert result.segments[1].byte_range == (75232, 82112)

    def test_empty_playlist_raises(self):
        with pytest.raises(ManifestError):
            parse_media_playlist("#EXTM3U\n#EXT-X-ENDLIST\n", BASE)


class TestInitSectionChanges:
    def test_init_is_repeated_when_returning_from_an_ad_break(self):
        body = (
            "#EXTM3U\n#EXT-X-TARGETDURATION:4\n"
            '#EXT-X-MAP:URI="a.mp4"\n#EXTINF:4,\na1.m4s\n'
            '#EXT-X-DISCONTINUITY\n#EXT-X-MAP:URI="ad.mp4"\n#EXTINF:4,\nad1.m4s\n'
            '#EXT-X-DISCONTINUITY\n#EXT-X-MAP:URI="a.mp4"\n#EXTINF:4,\na2.m4s\n'
            "#EXT-X-ENDLIST\n"
        )
        names = [
            s.url.rsplit("/", 1)[-1] for s in parse_media_playlist(body, BASE).segments
        ]
        assert names == ["a.mp4", "a1.m4s", "ad.mp4", "ad1.m4s", "a.mp4", "a2.m4s"]

    def test_vod_type_without_endlist_is_not_live(self):
        body = MEDIA_PLAYLIST_VOD.replace("#EXT-X-ENDLIST\n", "")
        assert parse_media_playlist(body, BASE).is_live is False
