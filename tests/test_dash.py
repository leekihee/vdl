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


def _mpd(body: str, attrs: str = 'mediaPresentationDuration="PT8S"') -> str:
    return f'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" {attrs}>{body}</MPD>'


def _video(inner: str, set_level: str = "") -> str:
    return (
        f'<AdaptationSet mimeType="video/mp4">{set_level}'
        f'<Representation id="v" bandwidth="9" width="1280" height="720">{inner}'
        "</Representation></AdaptationSet>"
    )


def _names(stream) -> list[str]:
    return [s.url.rsplit("/", 1)[-1] for s in stream.segments]


class TestAddressingModes:
    def test_representation_template_overrides_parent(self):
        own = '<SegmentTemplate media="own$Number$.m4s" duration="4"/>'
        parent = '<SegmentTemplate media="parent$Number$.m4s" duration="4"/>'
        result = parse_mpd(_mpd(f"<Period>{_video(own, parent)}</Period>"), BASE)
        assert _names(result.video[0]) == ["own1.m4s", "own2.m4s"]

    def test_template_attributes_are_inherited(self):
        own = '<SegmentTemplate><SegmentTimeline><S t="0" d="40"/></SegmentTimeline></SegmentTemplate>'
        parent = '<SegmentTemplate media="p$Time$.m4s" timescale="10"/>'
        result = parse_mpd(_mpd(f"<Period>{_video(own, parent)}</Period>"), BASE)
        assert _names(result.video[0]) == ["p0.m4s"]
        assert result.video[0].segments[0].duration == pytest.approx(4.0)

    def test_open_ended_timeline_repeat_fills_the_period(self):
        own = (
            '<SegmentTemplate media="s$Number$.m4s" timescale="1">'
            '<SegmentTimeline><S t="0" d="2" r="-1"/></SegmentTimeline></SegmentTemplate>'
        )
        result = parse_mpd(_mpd(f"<Period>{_video(own)}</Period>"), BASE)
        assert _names(result.video[0]) == ["s1.m4s", "s2.m4s", "s3.m4s", "s4.m4s"]

    def test_segment_list(self):
        own = (
            '<SegmentList duration="4"><Initialization sourceURL="i.mp4"/>'
            '<SegmentURL media="a.m4s"/><SegmentURL media="b.m4s" mediaRange="10-19"/>'
            "</SegmentList>"
        )
        stream = parse_mpd(_mpd(f"<Period>{_video(own)}</Period>"), BASE).video[0]
        assert _names(stream) == ["i.mp4", "a.m4s", "b.m4s"]
        assert stream.segments[0].is_init is True
        assert stream.segments[2].byte_range == (10, 10)

    def test_segment_base_is_one_whole_file(self):
        own = '<BaseURL>v720.mp4</BaseURL><SegmentBase indexRange="100-200"/>'
        stream = parse_mpd(_mpd(f"<Period>{_video(own)}</Period>"), BASE).video[0]
        assert _names(stream) == ["v720.mp4"]
        assert stream.segments[0].byte_range is None


class TestMultiPeriod:
    def test_periods_are_joined_into_one_variant(self):
        def period(n: int) -> str:
            tpl = (
                f'<SegmentTemplate media="p{n}-$Number$.m4s" '
                f'initialization="i{n}.mp4" duration="4"/>'
            )
            return f'<Period duration="PT8S">{_video("", tpl)}</Period>'

        body = period(1) + period(2)
        result = parse_mpd(_mpd(body, 'mediaPresentationDuration="PT16S"'), BASE)
        assert len(result.video) == 1
        assert _names(result.video[0]) == [
            "i1.mp4", "p1-1.m4s", "p1-2.m4s", "i2.mp4", "p2-1.m4s", "p2-2.m4s",
        ]
        assert [s.index for s in result.video[0].segments] == list(range(6))


class TestNonAudioSets:
    def test_text_and_image_sets_are_not_audio(self):
        extra = (
            '<AdaptationSet mimeType="text/vtt" lang="ko">'
            '<Representation id="t"><BaseURL>ko.vtt</BaseURL></Representation></AdaptationSet>'
            '<AdaptationSet mimeType="image/jpeg">'
            '<SegmentTemplate media="t$Number$.jpg" duration="4"/>'
            '<Representation id="i"/></AdaptationSet>'
        )
        own = '<SegmentTemplate media="s$Number$.m4s" duration="4"/>'
        result = parse_mpd(_mpd(f"<Period>{_video(own)}{extra}</Period>"), BASE)
        assert result.audio == ()
        assert [t.language for t in result.subtitles] == ["ko"]
        assert result.subtitles[0].segments[0].url.endswith("/ko.vtt")
