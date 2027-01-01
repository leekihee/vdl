"""사용자별 데이터 위치.

설정, 대기 목록, 로그인 프로필이 여기 들어간다. VDL_HOME 으로 바꿀 수 있다.
"""

from __future__ import annotations

import os
from pathlib import Path


def data_dir() -> Path:
    override = os.environ.get("VDL_HOME")
    return Path(override).expanduser() if override else Path.home() / ".vdl"


def profile_dir() -> Path:
    """로그인 세션을 담는 전용 브라우저 프로필."""
    return data_dir() / "browser-profile"
