"""화질/오디오 선택 로직 테스트."""

from __future__ import annotations

import pytest

from vdl.errors import VariantSelectionError
from vdl.manifest.select import (
    describe_variants,
    select_audio_track,
    select_variant,
)
from vdl.models import AudioTrack, Variant

V360 = Variant(url="v360.m3u8", bandwidth=800_000, width=640, height=360, audio_group="a1")
V480 = Variant(url="v480.m3u8", bandwidth=1_400_000, width=854, height=480, audio_group="a1")
V720 = Variant(url="v720.m3u8", bandwidth=2_400_000, width=1280, height=720, audio_group="a1")
V1080 = Variant(url="v1080.m3u8", bandwidth=5_800_000, width=1920, height=1080, audio_group="a1")

ALL = (V720, V360, V1080, V480)  # 일부러 뒤섞은 순서

KO = AudioTrack(url="ko.m3u8", group_id="a1", language="ko", name="Korean", is_default=True)
EN = AudioTrack(url="en.m3u8", group_id="a1", language="en", name="English")
COMMENTARY = AudioTrack(url="cm.m3u8", group_id="a2", language="en", name="Commentary")


class TestSelectVariant:
    def test_best_picks_highest_resolution(self):
        assert select_variant(ALL, "best") is V1080

    def test_default_spec_is_best(self):
        assert select_variant(ALL) is V1080

    def test_worst_picks_lowest_resolution(self):
        assert select_variant(ALL, "worst") is V360

    @pytest.mark.parametrize("spec", ["worst", "144p"])
    def test_low_quality_request_does_not_drop_the_picture(self, spec):
        # HLS 마스터에는 소리만 든 variant 가 섞여 있곤 한다
        sound = Variant(url="a.m3u8", bandwidth=41_000, codecs="mp4a.40.2")
        assert select_variant((*ALL, sound), spec) is V360

    def test_sound_only_stream_is_still_selectable(self):
        sound = Variant(url="a.m3u8", bandwidth=41_000, codecs="mp4a.40.2")
        assert select_variant((sound,), "worst") is sound

    def test_exact_height_match(self):
        assert select_variant(ALL, "720p") is V720
        assert select_variant(ALL, "720") is V720

    def test_no_exact_match_falls_back_to_highest_below(self):
        # 900p 요청 -> 900 이하 중 가장 높은 720p
        assert select_variant(ALL, "900p") is V720

    def test_request_below_all_falls_back_to_lowest(self):
        assert select_variant(ALL, "144p") is V360

    def test_request_above_all_falls_back_to_highest(self):
        assert select_variant(ALL, "4320p") is V1080

    def test_empty_variants_raises(self):
        with pytest.raises(VariantSelectionError):
            select_variant((), "best")

    def test_unknown_spec_raises(self):
        with pytest.raises(VariantSelectionError):
            select_variant(ALL, "초고화질")

    def test_bandwidth_breaks_tie_when_height_equal(self):
        low = Variant(url="a", bandwidth=1_000_000, width=1280, height=720)
        high = Variant(url="b", bandwidth=3_000_000, width=1280, height=720)
        assert select_variant((low, high), "best") is high

    def test_variants_without_height_use_bandwidth(self):
        a = Variant(url="a", bandwidth=500_000)
        b = Variant(url="b", bandwidth=2_000_000)
        assert select_variant((a, b), "best") is b


class TestSelectAudioTrack:
    def test_none_when_no_tracks(self):
        assert select_audio_track((), V720) is None

    def test_matches_variant_audio_group(self):
        track = select_audio_track((COMMENTARY, EN, KO), V720)
        assert track.group_id == "a1"

    def test_prefers_requested_language(self):
        track = select_audio_track((KO, EN), V720, language="en")
        assert track is EN

    def test_falls_back_to_default_when_language_missing(self):
        track = select_audio_track((KO, EN), V720, language="ja")
        assert track is KO

    def test_falls_back_to_first_when_no_default(self):
        a = AudioTrack(url="a.m3u8", group_id="a1", language="fr")
        b = AudioTrack(url="b.m3u8", group_id="a1", language="de")
        assert select_audio_track((a, b), V720) is a

    def test_variant_without_group_uses_any_track(self):
        plain = Variant(url="v.m3u8", height=720)
        assert select_audio_track((KO, EN), plain) is KO

    def test_language_match_is_case_insensitive(self):
        track = select_audio_track((KO, EN), V720, language="EN")
        assert track is EN


class TestDescribeVariants:
    def test_rows_sorted_high_to_low(self):
        rows = describe_variants(ALL)
        assert [r.resolution for r in rows] == ["1080p", "720p", "480p", "360p"]

    def test_index_is_one_based(self):
        rows = describe_variants(ALL)
        assert [r.index for r in rows] == [1, 2, 3, 4]

    def test_bitrate_formatted(self):
        rows = describe_variants(ALL)
        assert rows[0].bitrate == "5.8 Mbps"
        assert rows[3].bitrate == "800 kbps"

    def test_unknown_bitrate(self):
        rows = describe_variants((Variant(url="x", height=720),))
        assert rows[0].bitrate == "-"
