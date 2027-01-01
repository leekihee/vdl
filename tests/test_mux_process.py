"""ffmpeg 프로세스 관리 테스트."""

from __future__ import annotations

import asyncio
import sys
import time

import pytest

from vdl.download import mux


async def test_cancelling_kills_the_child_process(tmp_path):
    beat = tmp_path / "beat"
    code = (
        "import sys,time\n"
        "for i in range(200):\n"
        "    open(sys.argv[1],'w').write(str(i)); time.sleep(0.05)\n"
    )
    task = asyncio.create_task(
        mux._run([sys.executable, "-c", code, str(beat)], None, None)
    )
    deadline = time.monotonic() + 10
    while not beat.exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await asyncio.sleep(0.2)
    before = beat.read_text()
    await asyncio.sleep(0.5)
    assert beat.read_text() == before
