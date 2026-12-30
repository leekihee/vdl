"""DASH(MPD) 매니페스트 파서 테스트."""

from __future__ import annotations

import pytest

from vdl.errors import DrmProtectedError, ManifestError
from vdl.manifest.dash import parse_iso8601_duration, parse_mpd

from .fixtures import DASH_MPD, DASH_MPD_DRM, DASH_MPD_TIMELINE

BASE = "https://cdn.example.com/dash/manifest.mpd"


class TestIso8601Duration:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("PT0H10M30.5S", 630.5),
            ("PT1M", 60.0),
            ("PT20S", 20.0),
            ("PT2H", 7200.0),
            ("P1DT2H3M4S", 93784.0),
        ],
    )
    def test_valid_durations(self, raw, expected):
        assert parse_iso8601_duration(raw) == pytest.approx(expected)

    def test_none_returns_none(self):
        assert parse_iso8601_duration(None) is None

    def test_invalid_raises(self):
        with pytest.raises(ManifestError):
            parse_iso8601_duration("10분30초")


class TestParseMpdTemplate:
    def test_duration_parsed(self):
        result = parse_mpd(DASH_MPD, BASE)
        assert result.duration == pytest.approx(630.5)
        assert result.is_live is False

    def test_two_video_representations(self):
        result = parse_mpd(DASH_MPD, BASE)
        assert len(result.video) == 2
        assert {s.representation_id for s in result.video} == {"v360", "v720"}

    def test_variant_attributes(self):
        result = parse_mpd(DASH_MPD, BASE)
        hi = max(result.video, key=lambda s: s.variant.sort_key)
        assert hi.variant.width == 1280
        assert hi.variant.height == 720
        assert hi.variant.bandwidth == 2400000
        assert hi.variant.codecs == "avc1.4d401f"

    def test_segment_count_covers_full_duration(self):
        result = parse_mpd(DASH_MPD, BASE)
        hi = max(result.video, key=lambda s: s.variant.sort_key)
        # 630.5초 / 4초 = 158개 + init 1개
        assert len(hi.segments) == 159

    def test_init_segment_first(self):
        result = parse_mpd(DASH_MPD, BASE)
        hi = max(result.video, key=lambda s: s.variant.sort_key)
        assert hi.segments[0].is_init is True
        assert hi.segments[0].url == "https://cdn.example.com/dash/video/v720/init.mp4"

    def test_number_substitution_starts_at_start_number(self):
        result = parse_mpd(DASH_MPD, BASE)
        hi = max(result.video, key=lambda s: s.variant.sort_key)
        assert hi.segments[1].url == "https://cdn.example.com/dash/video/v720/seg-1.m4s"
        assert hi.segments[2].url == "https://cdn.example.com/dash/video/v720/seg-2.m4s"

    def test_segment_indices_are_sequential(self):
        result = parse_mpd(DASH_MPD, BASE)
        hi = max(result.video, key=lambda s: s.variant.sort_key)
        assert [s.index for s in hi.segments[:4]] == [0, 1, 2, 3]

    def test_audio_stream_parsed(self):
        result = parse_mpd(DASH_MPD, BASE)
        assert len(result.audio) == 1
        track = result.audio[0].audio
        assert track.language == "ko"
        assert result.audio[0].segments[0].is_init is True


class TestParseMpdTimeline:
    def test_timeline_expands_repeats(self):
        result = parse_mpd(DASH_MPD_TIMELINE, BASE)
        stream = result.video[0]
        # S(t=0,d=4000,r=2) -> 3개, S(d=8000) -> 1개, + init
        assert len(stream.segments) == 5

    def test_timeline_time_substitution(self):
        result = parse_mpd(DASH_MPD_TIMELINE, BASE)
        urls = [s.url for s in result.video[0].segments]
        assert urls[0] == "https://cdn.example.com/dash/chunks/v-hi-init.mp4"
        assert urls[1] == "https://cdn.example.com/dash/chunks/v-hi-0.m4s"
        assert urls[2] == "https://cdn.example.com/dash/chunks/v-hi-4000.m4s"
        assert urls[3] == "https://cdn.example.com/dash/chunks/v-hi-8000.m4s"
        assert urls[4] == "https://cdn.example.com/dash/chunks/v-hi-12000.m4s"

    def test_timeline_segment_durations(self):
        result = parse_mpd(DASH_MPD_TIMELINE, BASE)
        media = [s for s in result.video[0].segments if not s.is_init]
        assert [s.duration for s in media] == pytest.approx([4.0, 4.0, 4.0, 8.0])


class TestParseMpdErrors:
    def test_drm_mpd_rejected(self):
        with pytest.raises(DrmProtectedError):
            parse_mpd(DASH_MPD_DRM, BASE)

    def test_garbage_raises(self):
        with pytest.raises(ManifestError):
            parse_mpd("이건 XML 이 아닙니다", BASE)

    def test_empty_mpd_raises(self):
        empty = '<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011"></MPD>'
        with pytest.raises(ManifestError):
            parse_mpd(empty, BASE)
