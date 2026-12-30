#!/usr/bin/env python3
"""설치 없이 GUI를 바로 띄우는 진입점.

    python run_gui.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from vdl.gui.app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
