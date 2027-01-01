"""미디어 URL/MIME 분류 규칙 테스트."""

from __future__ import annotations

import pytest

from vdl.detect.patterns import (
    classify_content_type,
    classify_url,
    find_media_urls,
    is_likely_noise,
)
from vdl.models import MediaKind


class TestClassifyUrl:
    @pytest.mark.parametrize(
        "url,kind",
        [
            ("https://a.com/x/master.m3u8", MediaKind.HLS),
            ("https://a.com/x/index.M3U8?token=1", MediaKind.HLS),
            ("https://a.com/x/manifest.mpd", MediaKind.DASH),
            ("https://a.com/x/movie.mp4", MediaKind.DIRECT),
            ("https://a.com/x/movie.webm?sig=abc&e=1", MediaKind.DIRECT),
            ("https://a.com/x/clip.m4v", MediaKind.DIRECT),
            ("https://a.com/x/video.mkv", MediaKind.DIRECT),
            ("https://a.com/x/legacy.flv", MediaKind.DIRECT),
        ],
    )
    def test_known_extensions(self, url, kind):
        assert classify_url(url) is kind

    @pytest.mark.parametrize(
        "url",
        [
            "https://a.com/page.html",
            "https://a.com/script.js",
            "https://a.com/style.css",
            "https://a.com/poster.jpg",
            "https://a.com/",
        ],
    )
    def test_non_media_returns_none(self, url):
        assert classify_url(url) is None

    def test_path_keyword_without_extension(self):
        # 확장자가 없어도 경로에 playlist.m3u8 형태가 들어있으면 잡는다
        assert classify_url("https://a.com/hls/playlist.m3u8/seg") is MediaKind.HLS

    def test_segment_files_are_not_sources(self):
        # .ts 세그먼트 자체는 다운로드 시작점이 아니다
        assert classify_url("https://a.com/hls/seg00012.ts") is None


class TestClassifyContentType:
    @pytest.mark.parametrize(
        "content_type,kind",
        [
            ("application/vnd.apple.mpegurl", MediaKind.HLS),
            ("application/x-mpegURL; charset=utf-8", MediaKind.HLS),
            ("audio/mpegurl", MediaKind.HLS),
            ("application/dash+xml", MediaKind.DASH),
            ("video/mp4", MediaKind.DIRECT),
            ("video/webm", MediaKind.DIRECT),
        ],
    )
    def test_known_types(self, content_type, kind):
        assert classify_content_type(content_type) is kind

    @pytest.mark.parametrize(
        "content_type", ["text/html", "application/json", "image/png", "", None]
    )
    def test_unknown_types(self, content_type):
        assert classify_content_type(content_type) is None

    def test_mp2t_segment_is_not_a_source(self):
        assert classify_content_type("video/mp2t") is None


class TestFindMediaUrls:
    def test_finds_plain_url(self):
        text = 'var src = "https://cdn.a.com/hls/master.m3u8";'
        assert find_media_urls(text) == ["https://cdn.a.com/hls/master.m3u8"]

    def test_unescapes_json_slashes(self):
        text = r'{"file":"https:\/\/cdn.a.com\/hls\/master.m3u8"}'
        assert find_media_urls(text) == ["https://cdn.a.com/hls/master.m3u8"]

    def test_finds_multiple_and_dedupes(self):
        text = (
            'a="https://c.com/a.m3u8" b="https://c.com/b.mpd" '
            'c="https://c.com/a.m3u8"'
        )
        assert find_media_urls(text) == ["https://c.com/a.m3u8", "https://c.com/b.mpd"]

    def test_strips_trailing_punctuation(self):
        text = "재생 주소는 https://c.com/v/master.m3u8 입니다."
        assert find_media_urls(text) == ["https://c.com/v/master.m3u8"]

    def test_keeps_query_string(self):
        text = '"https://c.com/v/master.m3u8?token=abc123&e=99"'
        assert find_media_urls(text) == ["https://c.com/v/master.m3u8?token=abc123&e=99"]

    def test_protocol_relative_url(self):
        text = 'src="//cdn.a.com/hls/master.m3u8"'
        assert find_media_urls(text) == ["//cdn.a.com/hls/master.m3u8"]

    def test_no_match_returns_empty(self):
        assert find_media_urls("여기엔 영상 주소가 없습니다") == []


class TestIsLikelyNoise:
    @pytest.mark.parametrize(
        "url",
        [
            "https://ads.example.com/preroll.mp4",
            "https://a.com/advertisement/clip.m3u8",
            "https://a.com/tracking/beacon.mp4",
        ],
    )
    def test_ad_urls_flagged(self, url):
        assert is_likely_noise(url) is True

    def test_normal_url_not_flagged(self):
        assert is_likely_noise("https://cdn.a.com/vod/lecture03/master.m3u8") is False


class TestNoiseHostBoundary:
    @pytest.mark.parametrize("host", ["uploads", "downloads", "leads"])
    def test_words_ending_in_ads_are_not_ads(self, host):
        assert is_likely_noise(f"https://{host}.site.com/movie.mp4") is False

    @pytest.mark.parametrize("host", ["ads", "video-ads", "cdn.ads2"])
    def test_real_ad_hosts_still_match(self, host):
        assert is_likely_noise(f"https://{host}.site.com/movie.mp4") is True


class TestEncodedUrls:
    @pytest.mark.parametrize(
        "text",
        [
            r'{"u":"https:\u002F\u002Fcdn.x.com\u002Fa.m3u8"}',
            r'{"u":"https:\x2F\x2Fcdn.x.com\x2Fa.m3u8"}',
            '<a href="/p?src=https%3A%2F%2Fcdn.x.com%2Fa.m3u8&k=1">',
        ],
    )
    def test_escaped_forms_are_decoded(self, text):
        assert find_media_urls(text) == ["https://cdn.x.com/a.m3u8"]

    def test_html_entity_in_query_is_decoded(self):
        text = 'var u="https://cdn.x.com/a.m3u8?a=1&amp;b=2"'
        assert find_media_urls(text) == ["https://cdn.x.com/a.m3u8?a=1&b=2"]

    def test_entity_like_parameter_names_survive(self):
        url = "https://cdn.x.com/a.m3u8?a=1&region=kr&copy=2"
        assert find_media_urls(f'var u="{url}"') == [url]
