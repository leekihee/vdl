#!/usr/bin/env python3
"""설치 없이 바로 실행하는 진입점.

    python run.py "https://example.com/watch/123"

pip install -e . 를 하면 vdl 명령을 바로 쓸 수 있습니다.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from vdl.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
