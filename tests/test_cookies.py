"""쿠키 전송 규칙과 파일 읽기 테스트."""

from __future__ import annotations

import pytest

from vdl.cookies import Cookie, cookie_header, load_cookie_file
from vdl.errors import ConfigError


@pytest.mark.parametrize(
    "cookie,url,expected",
    [
        (Cookie("a", "1", ".x.com"), "https://cdn.x.com/v", True),
        (Cookie("a", "1", ".x.com"), "https://x.com/v", True),
        (Cookie("a", "1", ".x.com"), "https://evilx.com/v", False),
        (Cookie("a", "1", "x.com"), "https://cdn.x.com/v", False),
        (Cookie("a", "1", "x.com", path="/v"), "https://x.com/v/1", True),
        (Cookie("a", "1", "x.com", path="/v"), "https://x.com/video", False),
        (Cookie("a", "1", "x.com", secure=True), "http://x.com/", False),
        (Cookie("a", "1", "x.com", expires=1.0), "https://x.com/", False),
    ],
)
def test_matching(cookie, url, expected):
    assert cookie.matches(url) is expected


def test_header_joins_matching_cookies():
    jar = (Cookie("a", "1", ".x.com"), Cookie("b", "2", "y.com"), Cookie("c", "3", "x.com"))
    assert cookie_header(jar, "https://x.com/") == "a=1; c=3"
    assert cookie_header(jar, "https://z.com/") is None


def test_file_with_http_only_line(tmp_path):
    path = tmp_path / "c.txt"
    path.write_text(
        "# comment\n\n#HttpOnly_.x.com\tTRUE\t/\tTRUE\t0\tsid\tabc\n", encoding="utf-8"
    )
    assert load_cookie_file(path) == (Cookie("sid", "abc", ".x.com", secure=True),)


@pytest.mark.parametrize("content", ["", "x.com\tbroken line\n"])
def test_bad_file_is_rejected(tmp_path, content):
    path = tmp_path / "c.txt"
    path.write_text(content)
    with pytest.raises(ConfigError):
        load_cookie_file(path)
