"""테스트용 로컬 HTTP 서버. 경로 -> 응답 함수 표로 동작한다."""

from __future__ import annotations

import re
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Iterator, Mapping

Reply = tuple[int, str, bytes]
Route = Reply | Callable[["_Handler"], Reply]

_TYPES = {
    ".m3u8": "application/vnd.apple.mpegurl",
    ".mpd": "application/dash+xml",
    ".mp4": "video/mp4",
    ".vtt": "text/vtt",
    ".html": "text/html; charset=utf-8",
}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    routes: Mapping[str, Route] = {}
    root: Path | None = None
    seen: list[tuple[str, dict[str, str]]] = []

    def log_message(self, *_args) -> None:
        pass

    def do_HEAD(self) -> None:
        self._serve(send_body=False)

    def do_GET(self) -> None:
        self._serve(send_body=True)

    def _lookup(self) -> Reply:
        path = self.path.split("?", 1)[0]
        route = self.routes.get(path)
        if route is not None:
            return route(self) if callable(route) else route
        if self.root is not None:
            target = self.root / path.lstrip("/")
            if target.is_file():
                kind = _TYPES.get(target.suffix, "application/octet-stream")
                return 200, kind, target.read_bytes()
        return 404, "text/plain", b"not found"

    def _serve(self, send_body: bool) -> None:
        self.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
        status, kind, body = self._lookup()
        extra = {}
        match = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("range") or "")
        if match and status == 200:
            start = int(match[1])
            end = min(int(match[2]) if match[2] else len(body) - 1, len(body) - 1)
            extra["content-range"] = f"bytes {start}-{end}/{len(body)}"
            body, status = body[start : end + 1], 206
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(body)))
        for key, value in extra.items():
            self.send_header(key, value)
        self.end_headers()
        if send_body:
            try:
                self.wfile.write(body)
            except OSError:
                pass


@contextmanager
def serve(
    routes: Mapping[str, Route] | None = None, root: Path | None = None
) -> Iterator[tuple[str, list[tuple[str, dict[str, str]]]]]:
    """서버를 띄우고 (기본 주소, 요청 기록) 을 돌려준다."""
    seen: list[tuple[str, dict[str, str]]] = []
    handler = type(
        "Handler", (_Handler,), {"routes": routes or {}, "root": root, "seen": seen}
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        server.shutdown()
        server.server_close()
