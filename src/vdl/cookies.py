"""쿠키 저장 형식과 전송 규칙.

쿠키는 발급한 도메인에만 보내야 한다. 다른 도메인의 CDN 에 로그인 쿠키를
함께 보내면 세션이 새어 나간다. 그 판단을 여기 한 곳에서 한다.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping
from urllib.parse import urlsplit

from .errors import ConfigError

_HTTP_ONLY_PREFIX = "#HttpOnly_"


@dataclass(frozen=True, slots=True)
class Cookie:
    """쿠키 하나. domain 이 점으로 시작하면 하위 도메인에도 보낸다."""

    name: str
    value: str
    domain: str
    path: str = "/"
    secure: bool = False
    expires: float | None = None

    def matches(self, url: str) -> bool:
        """이 주소로 보내도 되는 쿠키인지 (RFC 6265 §5.1.3, §5.1.4)."""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        domain = self.domain.lower()
        if domain.startswith("."):
            bare = domain[1:]
            if host != bare and not host.endswith(domain):
                return False
        elif host != domain:
            return False
        if self.secure and parts.scheme != "https":
            return False
        if self.expires is not None and self.expires < time.time():
            return False
        return _path_matches(parts.path or "/", self.path or "/")


def _path_matches(request_path: str, cookie_path: str) -> bool:
    if request_path == cookie_path:
        return True
    prefix = cookie_path if cookie_path.endswith("/") else f"{cookie_path}/"
    return request_path.startswith(prefix)


def cookie_header(cookies: Iterable[Cookie], url: str) -> str | None:
    """url 에 보낼 Cookie 헤더 값. 보낼 것이 없으면 None."""
    usable = [c for c in cookies if c.matches(url)]
    # 더 구체적인 경로가 먼저 온다 (RFC 6265 §5.4)
    usable.sort(key=lambda c: len(c.path), reverse=True)
    return "; ".join(f"{c.name}={c.value}" for c in usable) or None


def from_playwright(raw: Iterable[Mapping[str, object]]) -> tuple[Cookie, ...]:
    """Playwright context.cookies() 결과를 변환한다."""
    out: list[Cookie] = []
    for item in raw:
        expires = item.get("expires")
        lifetime = float(expires) if isinstance(expires, (int, float)) else -1.0
        out.append(
            Cookie(
                name=str(item["name"]),
                value=str(item["value"]),
                domain=str(item["domain"]),
                path=str(item.get("path") or "/"),
                secure=bool(item.get("secure")),
                expires=lifetime if lifetime > 0 else None,
            )
        )
    return tuple(out)


def to_playwright(cookies: Iterable[Cookie]) -> list[dict[str, object]]:
    """Playwright context.add_cookies() 형식으로 변환한다."""
    return [
        {
            "name": c.name,
            "value": c.value,
            "domain": c.domain,
            "path": c.path,
            "secure": c.secure,
            "expires": c.expires if c.expires is not None else -1,
        }
        for c in cookies
    ]


def load_cookie_file(path: str | Path) -> tuple[Cookie, ...]:
    """브라우저 확장이 내보내는 Netscape 형식 cookies.txt 를 읽는다."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"쿠키 파일을 읽을 수 없습니다: {path}", hint=str(exc)) from exc

    cookies: list[Cookie] = []
    for number, line in enumerate(text.splitlines(), start=1):
        parsed = _parse_line(line, number)
        if parsed is not None:
            cookies.append(parsed)
    if not cookies:
        raise ConfigError(
            f"쿠키 파일에 쿠키가 없습니다: {path}",
            hint="Netscape 형식(cookies.txt)으로 내보낸 파일인지 확인하세요.",
        )
    return tuple(cookies)


def _parse_line(line: str, number: int) -> Cookie | None:
    text = line.rstrip("\r\n")
    if text.startswith(_HTTP_ONLY_PREFIX):
        text = text[len(_HTTP_ONLY_PREFIX) :]
    elif not text.strip() or text.startswith("#"):
        return None

    fields = text.split("\t")
    if len(fields) != 7:
        raise ConfigError(
            f"쿠키 파일 {number}번째 줄의 형식이 올바르지 않습니다.",
            hint="탭으로 구분된 7개 항목이어야 합니다 (Netscape 형식).",
        )
    domain, subdomains, cookie_path, secure, expires, name, value = fields
    try:
        lifetime = float(expires or 0)
    except ValueError as exc:
        raise ConfigError(f"쿠키 파일 {number}번째 줄의 만료 시각이 잘못됐습니다.") from exc

    if subdomains.upper() == "TRUE" and not domain.startswith("."):
        domain = f".{domain}"
    return Cookie(
        name=name,
        value=value,
        domain=domain,
        path=cookie_path or "/",
        secure=secure.upper() == "TRUE",
        expires=lifetime if lifetime > 0 else None,
    )
