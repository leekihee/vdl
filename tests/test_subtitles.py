"""자막 변환 테스트."""

from __future__ import annotations

import pytest

from vdl.download.subtitle_files import select_subtitles
from vdl.errors import ManifestError
from vdl.models import SubtitleTrack
from vdl.subtitles import Cue, decode_document, merge_vtt, parse_cues, parse_ttml, to_srt


def test_vtt_tags_settings_and_entities():
    text = (
        "WEBVTT\n\nSTYLE\n::cue{color:red}\n\n1\n00:01.500 --> 00:03.000 align:start\n"
        "<v Kim>안녕 &amp; <i>반가워</i></v>\n둘째 줄\n"
    )
    assert parse_cues(text) == (Cue(1.5, 3.0, "안녕 & <i>반가워</i>\n둘째 줄"),)


def test_srt_with_crlf_is_read():
    assert parse_cues("1\r\n01:00:00,000 --> 01:00:01,000\r\nhi\r\n") == (
        Cue(3600.0, 3601.0, "hi"),
    )


def test_cue_split_across_segments_is_joined():
    head = "WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:900000\n\n"
    parts = [
        f"{head}00:03.000 --> 00:04.000\nsame\n",
        f"{head}00:04.000 --> 00:05.000\nsame\n",
    ]
    assert merge_vtt(parts) == (Cue(3.0, 5.0, "same"),)


def test_ttml():
    body = (
        '<tt xmlns="http://www.w3.org/ns/ttml"><body><div>'
        '<p begin="00:00:01.500" end="00:00:03.000">첫<br/>둘</p>'
        '<p begin="4s" dur="500ms"><span>셋</span></p></div></body></tt>'
    ).encode()
    assert parse_ttml(body) == (Cue(1.5, 3.0, "첫\n둘"), Cue(4.0, 4.5, "셋"))


def test_srt_output_has_no_blank_line_inside_a_cue():
    assert to_srt([Cue(3661.5, 3662.0, "a\n\nb")]) == (
        "1\n01:01:01,500 --> 01:01:02,000\na\nb\n"
    )


def test_mp4_wrapped_subtitles_are_refused():
    with pytest.raises(ManifestError):
        decode_document([b"\x00\x00\x00\x18ftypiso6"])


def test_language_prefix_matches_region():
    tracks = [SubtitleTrack("1", "ko-KR"), SubtitleTrack("2", "en"), SubtitleTrack("3", "kok")]
    assert [t.url for t in select_subtitles(tracks, ("ko",))] == ["1"]
    assert len(select_subtitles(tracks)) == 3
