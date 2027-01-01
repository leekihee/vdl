"""정적 HTML 스캐너 테스트."""

from __future__ import annotations

from vdl.detect.static_scan import scan_html
from vdl.models import DiscoveryMethod, MediaKind

from .fixtures import (
    HTML_NO_VIDEO,
    HTML_WITH_IFRAME,
    HTML_WITH_JS_CONFIG,
    HTML_WITH_VIDEO_TAG,
)

PAGE = "https://site.example.com/watch/1"


class TestVideoTagScan:
    def test_finds_all_three_sources(self):
        result = scan_html(HTML_WITH_VIDEO_TAG, PAGE)
        urls = {s.url for s in result.sources}
        assert urls == {
            "https://cdn.example.com/og/movie.mp4",
            "https://site.example.com/media/main-1080p.mp4",
            "https://cdn.example.com/media/main.webm",
        }

    def test_relative_src_resolved_against_page(self):
        result = scan_html(HTML_WITH_VIDEO_TAG, PAGE)
        assert any(
            s.url == "https://site.example.com/media/main-1080p.mp4"
            for s in result.sources
        )

    def test_kind_is_direct(self):
        result = scan_html(HTML_WITH_VIDEO_TAG, PAGE)
        assert all(s.kind is MediaKind.DIRECT for s in result.sources)

    def test_found_by_static(self):
        result = scan_html(HTML_WITH_VIDEO_TAG, PAGE)
        assert all(s.found_by is DiscoveryMethod.STATIC for s in result.sources)

    def test_context_carries_page_url(self):
        result = scan_html(HTML_WITH_VIDEO_TAG, PAGE)
        assert all(s.context.page_url == PAGE for s in result.sources)
        assert result.sources[0].context.merged()["referer"] == PAGE

    def test_og_title_used(self):
        result = scan_html(HTML_WITH_VIDEO_TAG, PAGE)
        assert result.title == "샘플 영상 제목"

    def test_no_iframes(self):
        result = scan_html(HTML_WITH_VIDEO_TAG, PAGE)
        assert result.iframes == ()


class TestJsConfigScan:
    def test_finds_escaped_m3u8(self):
        result = scan_html(HTML_WITH_JS_CONFIG, PAGE)
        urls = {s.url for s in result.sources}
        assert "https://stream.example.com/hls/lecture03/master.m3u8" in urls

    def test_finds_mpd(self):
        result = scan_html(HTML_WITH_JS_CONFIG, PAGE)
        urls = {s.url for s in result.sources}
        assert "https://stream.example.com/dash/lecture03/manifest.mpd" in urls

    def test_hls_ranked_above_dash(self):
        result = scan_html(HTML_WITH_JS_CONFIG, PAGE)
        assert result.sources[0].kind is MediaKind.HLS
        assert result.sources[1].kind is MediaKind.DASH

    def test_title_tag_used_when_no_og_title(self):
        result = scan_html(HTML_WITH_JS_CONFIG, PAGE)
        assert result.title == "강의 03강"


class TestIframeScan:
    def test_iframe_resolved_and_returned(self):
        result = scan_html(HTML_WITH_IFRAME, PAGE)
        assert "https://site.example.com/embed/player?id=99" in result.iframes

    def test_ad_iframe_filtered_out(self):
        result = scan_html(HTML_WITH_IFRAME, PAGE)
        assert all("ads.example.net" not in url for url in result.iframes)

    def test_no_sources_in_iframe_page(self):
        result = scan_html(HTML_WITH_IFRAME, PAGE)
        assert result.sources == ()


class TestEmptyPage:
    def test_nothing_found(self):
        result = scan_html(HTML_NO_VIDEO, PAGE)
        assert result.sources == ()
        assert result.iframes == ()

    def test_title_is_none_without_title_tag(self):
        result = scan_html(HTML_NO_VIDEO, PAGE)
        assert result.title is None

    def test_empty_html_is_safe(self):
        result = scan_html("", PAGE)
        assert result.sources == ()
        assert result.iframes == ()
        assert result.title is None


class TestDeduplication:
    def test_same_url_from_tag_and_script_appears_once(self):
        html = """<html><body>
        <video><source src="https://cdn.a.com/v/master.m3u8"></video>
        <script>var u = "https://cdn.a.com/v/master.m3u8";</script>
        </body></html>"""
        result = scan_html(html, PAGE)
        assert len(result.sources) == 1

    def test_ad_source_is_excluded(self):
        html = """<html><body>
        <video><source src="https://cdn.a.com/vod/master.m3u8"></video>
        <script>var ad = "https://ads.a.com/preroll/master.m3u8";</script>
        </body></html>"""
        result = scan_html(html, PAGE)
        assert [s.url for s in result.sources] == ["https://cdn.a.com/vod/master.m3u8"]


class TestRelativeInScript:
    def test_relative_manifest_is_found_and_marked_weak(self):
        html = '<html><script>player({file:"/hls/master.m3u8?t=1"})</script></html>'
        result = scan_html(html, PAGE)
        url = "https://site.example.com/hls/master.m3u8?t=1"
        assert [s.url for s in result.sources] == [url]
        assert result.weak == frozenset({url})

    def test_bare_file_names_and_templates_are_ignored(self):
        html = """<html><script>var a="sample.mp4", b="/v/${id}.m3u8", c=".mp4";
        </script></html>"""
        assert scan_html(html, PAGE).sources == ()
