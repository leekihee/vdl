"""출력 파일명 생성 테스트."""

from __future__ import annotations

from pathlib import Path

from vdl.naming import safe_filename, unique_path


class TestSafeFilename:
    def test_plain_title(self):
        assert safe_filename("강의 3강 정리", "https://a.com/x") == "강의 3강 정리.mp4"

    def test_removes_windows_invalid_chars(self):
        result = safe_filename('a<b>c:d"e/f\\g|h?i*j', "https://a.com/x")
        for bad in '<>:"/\\|?*':
            assert bad not in result

    def test_collapses_whitespace(self):
        assert safe_filename("  많은    공백   ", "https://a.com/x") == "많은 공백.mp4"

    def test_strips_trailing_dots_and_spaces(self):
        # 윈도우는 점/공백으로 끝나는 이름을 허용하지 않는다
        assert safe_filename("제목...", "https://a.com/x") == "제목.mp4"

    def test_falls_back_to_url_basename(self):
        assert safe_filename(None, "https://a.com/videos/lecture03.mp4") == "lecture03.mp4"

    def test_falls_back_to_default_when_nothing_usable(self):
        assert safe_filename("", "https://a.com/") == "video.mp4"

    def test_ignores_url_query_in_basename(self):
        assert safe_filename(None, "https://a.com/v/main.m3u8?t=9") == "main.mp4"

    def test_custom_extension(self):
        assert safe_filename("클립", "https://a.com/x", ".mkv") == "클립.mkv"

    def test_long_title_truncated(self):
        name = safe_filename("가" * 300, "https://a.com/x")
        assert len(name) <= 124
        assert name.endswith(".mp4")

    def test_windows_reserved_name_is_escaped(self):
        assert safe_filename("CON", "https://a.com/x") != "CON.mp4"
        assert safe_filename("con", "https://a.com/x") != "con.mp4"

    def test_control_characters_removed(self):
        assert "\n" not in safe_filename("제\n목\t끝", "https://a.com/x")


class TestUniquePath:
    def test_returns_same_path_when_free(self, tmp_path: Path):
        target = tmp_path / "a.mp4"
        assert unique_path(target) == target

    def test_appends_counter_when_taken(self, tmp_path: Path):
        target = tmp_path / "a.mp4"
        target.write_bytes(b"x")
        assert unique_path(target) == tmp_path / "a (1).mp4"

    def test_counter_increments(self, tmp_path: Path):
        (tmp_path / "a.mp4").write_bytes(b"x")
        (tmp_path / "a (1).mp4").write_bytes(b"x")
        assert unique_path(tmp_path / "a.mp4") == tmp_path / "a (2).mp4"
